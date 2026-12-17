"""Net time saved, counted from what Tessella recorded instead of assumed.

    net = manual work avoided - time people spent reviewing

Manual work avoided is counted only for work that is finished and that Tessella really did:
approved clusters it had a verdict for, and repeats of a failure that an earlier decision
already covered. A rejected draft earns nothing: the person did that work themselves. An
open draft earns nothing until someone has reviewed it.

Each input has a source, shown next to it on the page:
  measured    taken from timestamps Tessella recorded
  calibrated  the median of manual investigations your team timed (`tessella calibrate`)
  assumed     a default, used only until one of the above exists

Machine time and avoided duplicate tickets are reported but never turned into hours: nobody
waits on a CI run, and a duplicate has no defensible price.
"""

from __future__ import annotations

import math
from datetime import datetime
from statistics import median

# A person who leaves a card open for an hour was not reviewing for an hour. Gaps longer than
# this are cut to it, so idle time cannot inflate the review cost (or hide it).
REVIEW_CAP_S = 600.0
# Used only while nothing better exists. Minutes.
ASSUMED = {"ticket_min": 30.0, "other_min": 15.0, "review_min": 3.0}
SMALL_SAMPLE = 5


def review_intervals(timeline: list[dict], cap_s: float = REVIEW_CAP_S) -> list[float | None]:
    """Seconds a person spent on each decision, in timeline order; None if it was not timed.

    The clock for a decision starts when its card was first shown, or at that reviewer's
    previous decision if that came later: cards are shown together, so the time between two
    decisions is the real time on the second one. Negative gaps count as zero."""
    last_by_reviewer: dict[str, datetime] = {}
    out: list[float | None] = []
    for row in timeline:
        decided, shown = row["decided_at"], row["shown_at"]
        previous = last_by_reviewer.get(row["by"])
        last_by_reviewer[row["by"]] = decided
        if shown is None:
            out.append(None)
            continue
        start = max(shown, previous) if previous else shown
        out.append(min(max((decided - start).total_seconds(), 0.0), cap_s))
    return out


def baseline(samples: list[dict]) -> dict:
    """Minutes a manual investigation takes, from timed samples where there are any.
    Two kinds: ones that ended in a ticket (investigate + write up) and ones that did not."""
    out: dict = {}
    for key, filed in (("ticket", True), ("other", False)):
        seconds = [s["seconds"] for s in samples if s["filed"] == filed]
        out[f"n_{key}"] = len(seconds)
        if seconds:
            out[f"{key}_min"] = round(median(seconds) / 60, 1)
            out[f"{key}_src"] = "calibrated"
        else:
            out[f"{key}_min"] = ASSUMED[f"{key}_min"]
            out[f"{key}_src"] = "assumed"
    return out


def _p90(values: list[float]) -> float:
    """The 90th percentile of the values."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(0.9 * len(ordered)) - 1)]


def _counts(clusters: list[dict], recalled: int) -> dict:
    """What finished work there is: judged clusters approved with or without a ticket,
    rejected ones, repeats recalled from an earlier decision, and clusters still open."""
    judged = [c for c in clusters if c["category"] != "none"]
    return {"approved_ticket": sum(1 for c in judged if c["state"] == "approved" and c["has_draft"]),
            "approved_other": sum(1 for c in judged if c["state"] == "approved" and not c["has_draft"]),
            "rejected": sum(1 for c in judged if c["state"] == "rejected"),
            "recalled": recalled,
            "open": sum(1 for c in clusters if c["state"] == "open")}


def _review(timeline: list[dict]) -> dict:
    """Time spent reviewing: measured where there are timestamps, the median of those (or the
    assumed default) for the reviews made before timing existed."""
    intervals = review_intervals(timeline)
    timed = [i for i in intervals if i is not None]
    untimed = len(intervals) - len(timed)
    if timed:
        each_min, source = median(timed) / 60, ("measured" if not untimed else "partly measured")
    else:
        each_min, source = ASSUMED["review_min"], ("assumed" if intervals else "none")
    rejected_min = sum((i / 60 if i is not None else each_min)
                       for i, row in zip(intervals, timeline) if row["action"] == "reject")
    return {"n": len(intervals), "timed": len(timed), "untimed": untimed,
            "each_min": each_min, "src": source,
            "timed_total_min": sum(timed) / 60, "total_min": sum(timed) / 60 + untimed * each_min,
            "median_s": median(timed) if timed else None, "p90_s": _p90(timed) if timed else None,
            "rejected_min": rejected_min, "cap_min": REVIEW_CAP_S / 60}


def _avoided(counts: dict, base: dict) -> dict:
    """Manual work avoided, in minutes: each kind of finished work times its baseline."""
    ticket = counts["approved_ticket"] * base["ticket_min"]
    other = counts["approved_other"] * base["other_min"]
    repeat = counts["recalled"] * base["other_min"]
    return {"ticket_min": ticket, "other_min": other, "repeat_min": repeat,
            "total_min": ticket + other + repeat}


def _assumed(counts: dict, base: dict, review: dict) -> list[str]:
    """The inputs still assumed rather than measured or calibrated, in words for the page."""
    out = []
    if counts["approved_ticket"] and base["ticket_src"] == "assumed":
        out.append("time to investigate and write up a ticket")
    if (counts["approved_other"] or counts["recalled"]) and base["other_src"] == "assumed":
        out.append("time to investigate a failure")
    if review["src"] == "assumed":
        out.append("review time")
    elif review["src"] == "partly measured":
        untimed = review["untimed"]
        out.append(f"review time for {untimed} untimed review{'s' if untimed != 1 else ''}")
    return out


def _machine_time(runs: list[dict]) -> dict:
    """How long Tessella itself ran, and how much of it was model time. Shown, never subtracted."""
    timed_runs = [r for r in runs if r.get("duration_s") is not None]
    return {"runs": len(runs), "timed_runs": len(timed_runs),
            "seconds": sum(r["duration_s"] for r in timed_runs),
            "model_seconds": sum(r.get("model_s") or 0 for r in timed_runs)}


def compute(clusters: list[dict], timeline: list[dict], samples: list[dict], runs: list[dict],
            duplicates: int) -> dict:
    """Net time saved and every input behind it. `clusters` carry state
    ('open'|'approved'|'rejected'), has_draft and category; repeats recalled from an earlier
    decision are counted from the runs."""
    base = baseline(samples)
    counts = _counts(clusters, sum(r.get("recalled") or 0 for r in runs))
    review = _review(timeline)
    avoided = _avoided(counts, base)
    return {
        "has_data": bool(counts["approved_ticket"] or counts["approved_other"] or counts["recalled"]
                         or review["n"]),
        "baseline": base,
        "counts": counts,
        "avoided": avoided,
        "review": review,
        "net_min": avoided["total_min"] - review["total_min"],
        "assumed": _assumed(counts, base, review),
        "compute": _machine_time(runs),
        "duplicates_avoided": duplicates,
    }
