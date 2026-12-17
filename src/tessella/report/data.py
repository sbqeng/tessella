"""The report's data: `build` turns the store and the model audit log into one plain dict
(easy to test, easy to dump as JSON). Every number on the page comes from it."""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from tessella import board
from tessella.board import outcomes as outcomes_mod
from tessella.config import Settings
from tessella.memory.store import Store
from tessella.models import Action, Case, EvidenceKind
from tessella.report import timevalue
from tessella.report.text import readable_time, safe_url

# Order is the colour order (see the CSS tokens); "none" means no verdict yet.
CATEGORIES = ["product_bug", "test_bug", "flaky", "environment", "test_data", "unknown", "none"]
LABELS = {
    "product_bug": "Product bug", "test_bug": "Test bug", "flaky": "Flaky",
    "environment": "Environment", "test_data": "Test data", "unknown": "Unknown",
    "none": "No verdict yet",
}
MIN_DECISIONS_FOR_TREND = 5
MAX_CASE_ROWS = 300  # the table is a lookup, not an export; the page stays light for big suites
MIN_OUTCOMES_FOR_RATE = 5


def _read_audit(path: Path) -> list[dict]:
    """Model-call records, oldest first. A missing file or a damaged line is skipped."""
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(errors="replace").splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out


def _models(records: list[dict], settings: Settings) -> dict:
    """Model calls from the audit log grouped by role, model and where it ran, with the data
    policy, for the Models panel."""
    groups: dict[tuple, dict] = {}
    for r in records:
        key = (r.get("role", "?"), r.get("model", "?"), r.get("location", "?"), r.get("host", "?"))
        g = groups.setdefault(key, {"role": key[0], "model": key[1], "location": key[2],
                                    "host": key[3], "calls": 0, "chars": 0, "images": 0,
                                    "first": r.get("at"), "last": r.get("at")})
        g["calls"] += 1
        g["chars"] += int(r.get("chars") or 0)
        g["images"] += int(r.get("images") or 0)
        g["last"] = r.get("at") or g["last"]
    classes = Counter(c for r in records for c in r.get("data_classes", []))
    cloud = [r for r in records if r.get("location") == "cloud"]
    policy = settings.data_policy
    return {
        "calls": len(records),
        "cloud_calls": len(cloud),
        "local_calls": len(records) - len(cloud),
        "human_approved": sum(1 for r in records if r.get("approved_by_human")),
        "images": sum(int(r.get("images") or 0) for r in records),
        "chars": sum(int(r.get("chars") or 0) for r in records),
        "hosts": sorted({r.get("host", "?") for r in records}),
        "data_classes": dict(classes.most_common()),
        "groups": sorted(groups.values(), key=lambda g: -g["calls"]),
        "first": records[0].get("at") if records else None,
        "last": records[-1].get("at") if records else None,
        "policy": {"may_leave": [c for c in policy.may_leave if policy.allows(c)],
                   "never_leaves": list(policy.never_leaves)},
    }


def _outcome_summary(store: Store) -> dict:
    """What Jira said about each filed ticket the last time `tessella sync` ran."""
    filed = store.filed_tickets()
    rows = [o for o in store.outcomes() if o["key"] in {t["key"] for t in filed}]
    counts = Counter(o["outcome"] for o in rows)
    closed = sum(counts[k] for k in ("fixed", "not_a_bug", "duplicate", "other"))
    days = []
    for o in rows:
        if o["outcome"] != "fixed" or not (o["created"] and o["resolved"]):
            continue
        try:
            span = datetime.fromisoformat(o["resolved"]) - datetime.fromisoformat(o["created"])
        except ValueError:
            continue
        days.append(max(span.total_seconds() / 86400, 0.0))
    days.sort()
    return {
        "filed": len(filed), "checked": len(rows), "counts": dict(counts), "closed": closed,
        "fixed_rate": round(counts["fixed"] / closed, 3) if closed else None,
        "enough": closed >= MIN_OUTCOMES_FOR_RATE,
        "median_fix_days": round(days[len(days) // 2], 1) if days else None,
        "last_checked": max((o["checked_at"] for o in rows), default=None),
        "by_key": {o["key"]: o for o in rows},
    }


def _compare(runs: list[dict], titles: dict[str, str], states: dict[str, str]) -> dict:
    """The latest run against the one before it. 'Not seen' is not 'fixed': a cluster also
    disappears when its tests were not part of that run, and the page says so."""
    if len(runs) < 2:
        return {"has": False, "runs": len(runs)}
    last, prev = runs[-1], runs[-2]
    earlier = {sig for r in runs[:-2] for sig in r["detail"]}
    now_, before = set(last["detail"]), set(prev["detail"])

    def rows(sigs, source):
        """The clusters in `sigs` as table rows, the most failures first."""
        return [{"signature": sig, "title": titles.get(sig, sig[:8]), "failures": source[sig],
                 "state": states.get(sig, "open")}
                for sig in sorted(sigs, key=lambda x: (-source[x], x))]

    return {
        "has": True, "runs": len(runs), "at": last["at"], "prev_at": prev["at"],
        "failures": last["failures"], "prev_failures": prev["failures"],
        "new": rows(now_ - before - earlier, last["detail"]),
        "returned": rows((now_ - before) & earlier, last["detail"]),
        "recurring": rows(now_ & before, last["detail"]),
        "gone": rows(before - now_, prev["detail"]),
    }


def _trend(runs: list[dict], clusters: list[dict], decisions: dict, last: int = 12) -> list[dict]:
    """The recent runs in plain counts: failed tests, bugs, flaky tests, and how many have a
    ticket. By when each ran, since merged runs arrive out of order."""
    kinds = {c["signature"]: c["category"] for c in clusters}
    out = []
    for r in sorted(runs, key=lambda x: x["at"])[-last:]:
        detail = r["detail"]
        at = datetime.fromisoformat(r["at"])
        out.append({
            "at": r["at"], "day": f"{at.day} {at:%b}", "failed": sum(detail.values()),
            "bugs": sum(n for s, n in detail.items() if kinds.get(s) in ("product_bug", "test_bug")),
            "flaky": sum(n for s, n in detail.items() if kinds.get(s) == "flaky"),
            "tickets": sum(n for s, n in detail.items() if getattr(decisions.get(s), "ticket_key", None)),
        })
    return out


def _draft_for_drawer(draft) -> dict:
    """The ticket approving would file, so the dashboard can show it before filing."""
    return {"title": draft.title, "description": draft.description,
            "steps": draft.steps_to_reproduce, "actual": draft.actual_result,
            "expected": draft.expected_result, "environment": draft.environment,
            "root_cause": draft.root_cause, "fix": draft.suggested_fix,
            "screenshots": len(draft.images), "duplicates": draft.possible_duplicates,
            "edited_by": draft.edited_by, "changed": sorted(draft.original),
            "patch": draft.patch, "patch_status": draft.patch_status}


def _outcome_text(outcome: dict | None) -> str | None:
    """What became of the cluster's ticket, in words, with Jira's resolution when known."""
    if not outcome:
        return None
    resolution = f" ({outcome['resolution']})" if outcome.get("resolution") else ""
    return outcomes_mod.LABELS[outcome["outcome"]] + resolution


def _cluster_drawer(cluster: dict, runs_seen: int, review_s: dict[str, float],
                    outcome: dict | None) -> dict:
    """What the drawer shows that is the same for every test of a cluster: verdict, cited
    evidence, decision, ticket and how often it came back."""
    lead, verdict = cluster["lead"], cluster["lead"].verdict
    cited = set(verdict.evidence_used) if verdict else set()
    return {
        "verdict": LABELS[cluster["category"]], "confidence": cluster["confidence"],
        "root_cause": verdict.root_cause if verdict else "",
        "actual": verdict.actual_result if verdict else "",
        "expected": verdict.expected_result if verdict else "",
        "fix": verdict.suggested_fix if verdict else "",
        "evidence": [{"kind": e.kind.value, "summary": e.summary[:200], "ref": e.ref or "",
                      "cited": i in cited} for i, e in enumerate(lead.evidence[:8])],
        "state": cluster["state"], "reason": cluster["reason"], "by": cluster["by"],
        "decided": readable_time(cluster["decided_at"]) if cluster["decided_at"] else "",
        "review_s": review_s.get(cluster["signature"]),
        "ticket": cluster["ticket_key"], "url": safe_url(cluster["ticket_url"]),
        "outcome": _outcome_text(outcome),
        "cluster": cluster["signature"][:8], "size": len(cluster["tests"]),
        "runs": runs_seen, "reopened": lead.reopened_from,
    }


def _test_drawer(test: Case, cluster: dict, shared: dict) -> dict:
    """The drawer of one test: the cluster's shared part, plus its own message and stack, and
    the images and draft when it is the lead."""
    lead = cluster["lead"]
    is_lead = test is lead
    return {
        "title": test.title, "message": test.message[:500],
        "stack": "\n".join(test.stack.splitlines()[:8]), **shared,
        "images": (len(lead.screenshots) + sum(1 for e in lead.evidence if e.image)) if is_lead else 0,
        "draft": _draft_for_drawer(lead.draft) if lead.draft and is_lead else None,
    }


def _details(clusters: list[dict], runs: list[dict], review_s: dict[str, float],
             by_key: dict[str, dict]) -> dict[str, dict]:
    """What the tile drawer shows for each failure, for at most MAX_CASE_ROWS tests. Trimmed:
    the page is a summary, and the full text stays in the store."""
    seen = Counter(sig for run in runs for sig in run["detail"])
    shared = {c["signature"]: _cluster_drawer(c, seen.get(c["signature"], 0), review_s,
                                              by_key.get(c["ticket_key"] or ""))
              for c in clusters}
    tests = [(test, c) for c in clusters for test in c["members"]][:MAX_CASE_ROWS]
    return {test.id: _test_drawer(test, c, shared[c["signature"]]) for test, c in tests}


def _statuses(view, leads: dict[str, Case], in_latest: bool) -> dict[str, dict]:
    """Each cluster's board status for the page: its status, note, ticket links, whether it
    is in the latest run, its category, and whether it was approved without being filed."""
    status = {}
    for row in board.classify(view):
        lead, decision = leads[row.signature], view.decisions.get(row.signature)
        if row.status == board.Status.on_board and decision is not None:
            links = [{"key": decision.ticket_key, "url": decision.ticket_url}]
        else:
            links = [{"key": m["key"], "url": m.get("url")}
                     for m in (lead.draft.jira_matches if lead.draft else [])]
        unfiled = bool(decision and decision.action == Action.approve and not decision.ticket_key
                       and not decision.pending)
        status[row.signature] = {"status": row.status.value, "note": row.note, "links": links,
                                 "latest": in_latest, "category": row.category, "unfiled": unfiled}
    return status


def _board(runs: list[dict], by_sig: dict[str, list[Case]], decisions: dict) -> dict:
    """Every stored cluster as the board sees it, decisions made since included: already
    filed, probably filed, a new draft, or a person's call. The latest run's clusters come
    first and carry the headline; older ones stay listed, marked as not in that run."""
    latest = [sig for sig in (runs[-1]["detail"] if runs else {}) if sig in by_sig]
    older = [sig for sig in by_sig if sig not in latest]
    leads = {sig: _lead(by_sig[sig]) for sig in latest + older}

    def view(sigs):
        """A triage-shaped view of these clusters, so board.classify can be reused."""
        return SimpleNamespace(clusters={sig: [leads[sig]] for sig in sigs}, jira_matches={},
                               decisions={sig: decisions[sig] for sig in sigs if sig in decisions})

    status = {**_statuses(view(latest), leads, True), **_statuses(view(older), leads, False)}
    counts = Counter(status[sig]["status"] for sig in latest)
    return {"has": bool(latest), "at": runs[-1]["at"] if runs else None,
            "headline": board.headline(view(latest)) if latest else "",
            "failures": sum(runs[-1]["detail"].values()) if latest else 0,
            "counts": dict(counts), "latest": latest, "status": status}


def _lead(members: list[Case]) -> Case:
    """The case that speaks for its cluster: the one investigated (its verdict cites evidence),
    else the first with a verdict, else the first."""
    return next((m for m in members if m.cited_evidence()),
                next((m for m in members if m.verdict), members[0]))


def _cluster(sig: str, members: list[Case], decision) -> dict:
    """One cluster as the page shows it: its lead's verdict and the decision on it."""
    lead = _lead(members)
    v, d = lead.verdict, decision
    state = "open" if d is None else "rejected" if d.action == Action.reject else "approved"
    return {
        "signature": sig,
        "category": v.category.value if v else "none",
        "confidence": v.confidence if v else None,
        "state": state,
        "has_draft": bool(lead.draft),
        "ticket_key": getattr(d, "ticket_key", None),
        "ticket_url": getattr(d, "ticket_url", None),
        "reason": d.reason.value if d is not None and d.reason else None,
        "decided_at": d.at.isoformat() if d is not None else None,
        "root_cause": v.root_cause if v else "",
        "tests": [{"id": m.id, "title": m.title,
                   "screenshots": len(m.screenshots), "evidence": len(m.evidence)}
                  for m in members],
        "by": d.by if d is not None else None,
        "members": members,
        "lead": lead,
    }


def _agreement(approved: list[dict], rejected: list[dict]) -> dict:
    """Reviewer agreement per category. Only decisions count: an open cluster is not a vote
    either way."""
    per_cat = {}
    for cat in CATEGORIES:
        a = sum(1 for c in approved if c["category"] == cat)
        r = sum(1 for c in rejected if c["category"] == cat)
        if a or r:
            per_cat[cat] = {"approved": a, "rejected": r}
    return per_cat


def _evidence_stats(judged: list[dict]) -> dict:
    """How well the judged clusters' verdicts are backed."""
    def share(pred) -> float | None:
        """The share of judged clusters whose lead case passes the test, or None."""
        return round(sum(1 for c in judged if pred(c["lead"])) / len(judged), 3) if judged else None

    return {
        "judged": len(judged),
        "avg_items": round(sum(len(c["lead"].evidence) for c in judged) / len(judged), 1)
        if judged else None,
        "with_screenshot": share(lambda case: bool(case.screenshots)),
        "with_rerun": share(lambda case: any(e.kind == EvidenceKind.rerun for e in case.evidence)),
        "citing_evidence": share(lambda case: bool(case.verdict and case.verdict.evidence_used)),
    }


def _groups(clusters: list[dict]) -> dict[str, list[dict]]:
    """The clusters by how far they got: judged, drafted, decided, approved, rejected."""
    decided = [c for c in clusters if c["state"] != "open"]
    return {"judged": [c for c in clusters if c["category"] != "none"],
            "drafted": [c for c in clusters if c["has_draft"]],
            "decided": decided,
            "approved": [c for c in decided if c["state"] == "approved"],
            "rejected": [c for c in decided if c["state"] == "rejected"]}


def _totals(n_fail: int, clusters: list[dict], g: dict[str, list[dict]]) -> dict:
    """The counts the page's headline and funnel are built from."""
    drafted, approved = g["drafted"], g["approved"]
    return {
        "failures": n_fail, "clusters": len(clusters), "judged": len(g["judged"]),
        "drafted": len(drafted), "decided": len(g["decided"]), "approved": len(approved),
        "rejected": len(g["rejected"]), "open": len(clusters) - len(g["decided"]),
        "filed": sum(1 for c in approved if c["ticket_key"]),
        "drafted_reviewed": sum(1 for c in drafted if c["state"] != "open"),
        "drafted_approved": sum(1 for c in drafted if c["state"] == "approved"),
        "drafted_filed": sum(1 for c in drafted if c["state"] == "approved" and c["ticket_key"]),
    }


_NOT_ANALYSED = ("Tessella has not analysed this failure yet. Run tessella triage with a "
                 "model here, or decide it yourself below.")


def _say_what_to_do(details: dict, clusters: list[dict], board_view: dict, decisions: dict) -> None:
    """The drawer says what to do, and offers the matching decision first."""
    for cluster in clusters:
        status = board_view["status"].get(cluster["signature"], {})
        note = _NOT_ANALYSED if cluster["category"] == "none" else status.get("note", "")
        todo = {"todo": note, "category": cluster["category"], "lead": cluster["lead"].id,
                "unfiled": status.get("unfiled", False),
                "pending": bool(getattr(decisions.get(cluster["signature"]), "pending", False))}
        details.update({m.id: {**details[m.id], **todo} for m in cluster["members"] if m.id in details})


def _time(store: Store, clusters: list[dict], runs: list[dict]) -> tuple[dict, dict]:
    """The time-saved figures, and each cluster's measured review time."""
    timeline = store.review_timeline()
    review_s = {row["signature"]: sec for row, sec in
                zip(timeline, timevalue.review_intervals(timeline)) if sec is not None}
    time = timevalue.compute(
        clusters=[{"state": c["state"], "has_draft": c["has_draft"], "category": c["category"]}
                  for c in clusters],
        timeline=timeline, samples=store.manual_samples(), runs=runs,
        duplicates=sum(1 for _, d in store.all_decisions() if d.linked_existing))
    return time, review_s


def _recurring(runs: list[dict], titles: dict[str, str]) -> list[dict]:
    """Clusters that showed up in more than one run, the most often first."""
    seen = Counter(sig for run in runs for sig in run["detail"])
    return [{"signature": sig, "runs": n, "title": titles.get(sig, "")}
            for sig, n in seen.most_common() if n >= 2]


def _categories(clusters: list[dict]) -> dict[str, int]:
    """How many clusters each category has, in colour order, leaving out empty ones."""
    counts = Counter(c["category"] for c in clusters)
    return {category: counts[category] for category in CATEGORIES if counts[category]}


def _trust(groups: dict[str, list[dict]]) -> dict:
    """Reviewer agreement per category, why drafts were rejected, and whether there are
    enough decisions to read a trend."""
    return {"per_category": _agreement(groups["approved"], groups["rejected"]),
            "reasons": dict(Counter(c["reason"] for c in groups["rejected"] if c["reason"])),
            "enough": len(groups["decided"]) >= MIN_DECISIONS_FOR_TREND}


def build(settings: Settings, store: Store, now: datetime | None = None,
          project: str | None = None) -> dict:
    """Everything the page shows, built from the store and the audit log, as a plain dict."""
    now = now or datetime.now()
    cases = store.all_cases()
    decisions = dict(store.all_decisions())  # latest wins
    runs = store.runs()
    by_sig: dict[str, list[Case]] = {}
    for c in cases:
        by_sig.setdefault(c.signature, []).append(c)
    clusters = sorted((_cluster(sig, members, decisions.get(sig)) for sig, members in by_sig.items()),
                      key=lambda c: (-len(c["tests"]), c["signature"]))
    g = _groups(clusters)
    titles = {c["signature"]: c["tests"][0]["title"] for c in clusters}
    time, review_s = _time(store, clusters, runs)
    outcome = _outcome_summary(store)
    board_view = _board(runs, by_sig, decisions)
    details = _details(clusters, runs, review_s, outcome["by_key"])
    _say_what_to_do(details, clusters, board_view, decisions)
    return {
        "board": board_view,
        "generated_at": now.isoformat(timespec="seconds"),
        "project": project or Path.cwd().name,
        "source": settings.storage.path,
        "folder": str(Path.cwd()),
        "board_name": settings.board,
        "totals": _totals(len(cases), clusters, g),
        "categories": _categories(clusters),
        "trust": _trust(g),
        "evidence": _evidence_stats(g["judged"]),
        "runs": runs,
        "recurring": _recurring(runs, titles),
        "models": _models(_read_audit(Path(settings.data_policy.audit_log)), settings),
        "time": time,
        "outcomes": {k: v for k, v in outcome.items() if k != "by_key"},
        "compare": _compare(runs, titles, {c["signature"]: c["state"] for c in clusters}),
        "trend": _trend(runs, clusters, decisions),
        "details": details,
        "clusters": clusters,
    }
