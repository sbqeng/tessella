"""Bringing another Tessella database (a CI run, a teammate's copy) into this one, table by
table. Each step adds only what is missing, so merging the same file twice adds nothing.

Nothing is overwritten except: a case with no verdict here takes the other copy's verdict, a
newer run's copy replaces a case that fails a new way or that nobody decided or edited here, an
earlier first-shown time wins, and the newer ticket check wins."""

from __future__ import annotations

import json
from sqlite3 import Connection

_NO_VERDICT = '"verdict":null'


def _edited(payload: str) -> bool:
    """Has a reviewer changed this case's draft? Their words are not replaced by a merge."""
    draft = json.loads(payload).get("draft") or {}
    return bool(draft.get("original"))


def _judged(payload: str) -> bool:
    """Does this stored case have a verdict?"""
    return _NO_VERDICT not in payload.replace(" ", "")


def _cases(mine: Connection, theirs: Connection) -> int:
    """Copy the cases this database lacks, and newer or judged copies of ones it has (see the
    module rules). Returns how many were added."""
    here = {cid: (payload, created, sig) for cid, payload, created, sig in
            mine.execute("SELECT id, payload, created_at, signature FROM cases")}
    decided_here = {r[0] for r in mine.execute("SELECT case_id FROM decisions WHERE action != 'delete'")}
    added = 0
    for cid, sig, origin, title, payload, created in theirs.execute(
            "SELECT id, signature, origin, title, payload, created_at FROM cases"):
        if cid not in here:
            mine.execute("INSERT INTO cases (id, signature, origin, title, payload, created_at) "
                          "VALUES (?, ?, ?, ?, ?, ?)", (cid, sig, origin, title, payload, created))
            added += 1
            continue
        payload_here, created_here, sig_here = here[cid]
        if not _judged(payload_here) and _judged(payload):
            mine.execute("UPDATE cases SET payload = ? WHERE id = ?", (payload, cid))
        elif created > created_here and _judged(payload) and (
                sig != sig_here  # the same test, failing a new way
                or (cid not in decided_here and not _edited(payload_here))):
            mine.execute("UPDATE cases SET signature = ?, title = ?, payload = ?, created_at = ? "
                         "WHERE id = ?", (sig, title, payload, created, cid))
    return added


def _decisions(mine: Connection, theirs: Connection) -> int:
    """Copy the decisions this database lacks, matched on case, action and time. Returns how many
    were added."""
    seen = {(c, a, t) for c, a, t in mine.execute("SELECT case_id, action, at FROM decisions")}
    added = 0
    for row in theirs.execute(
            "SELECT case_id, signature, action, reason, by, at, board, ticket_key, "
            "ticket_url, linked_existing, pending FROM decisions ORDER BY id"):
        if (row[0], row[2], row[5]) not in seen:
            mine.execute("INSERT INTO decisions (case_id, signature, action, reason, by, at, board, "
                         "ticket_key, ticket_url, linked_existing, pending) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", row)
            added += 1
    return added


def _undo_reopened(mine: Connection, theirs: Connection) -> None:
    """A rejection the other side re-checked and undid is undone here too."""
    for sig, rejected_at, at in theirs.execute("SELECT signature, rejected_at, at FROM reopened"):
        mine.execute("INSERT OR IGNORE INTO reopened (signature, rejected_at, at) VALUES (?, ?, ?)",
                     (sig, rejected_at, at))
        mine.execute("DELETE FROM decisions WHERE signature = ? AND at = ? AND action = 'reject'",
                     (sig, rejected_at))


def _runs(mine: Connection, theirs: Connection) -> int:
    """Copy the triage runs this database lacks, matched on time. Returns how many were added."""
    seen = {r[0] for r in mine.execute("SELECT at FROM runs")}
    added = 0
    for row in theirs.execute("SELECT at, failures, clusters, recalled, drafted, detail, duration_s, "
                              "model_s FROM runs ORDER BY id"):
        if row[0] not in seen:
            mine.execute("INSERT INTO runs (at, failures, clusters, recalled, drafted, detail, "
                         "duration_s, model_s) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", row)
            added += 1
    return added


def _events(mine: Connection, theirs: Connection) -> int:
    """The earlier first-shown time wins: it starts the review clock."""
    here = {(c, k): a for c, k, a in mine.execute("SELECT case_id, kind, at FROM case_events")}
    added = 0
    for cid, kind, at in theirs.execute("SELECT case_id, kind, at FROM case_events"):
        if (cid, kind) not in here:
            mine.execute("INSERT INTO case_events (case_id, kind, at) VALUES (?, ?, ?)", (cid, kind, at))
            added += 1
        elif at < here[(cid, kind)]:
            mine.execute("UPDATE case_events SET at = ? WHERE case_id = ? AND kind = ?", (at, cid, kind))
    return added


def _samples(mine: Connection, theirs: Connection) -> int:
    """Copy the timed manual investigations this database lacks. Returns how many were added."""
    seen = {(a, s, b) for a, s, b in mine.execute("SELECT at, seconds, by FROM manual_samples")}
    added = 0
    for row in theirs.execute("SELECT at, seconds, filed, signature, note, by, source "
                              "FROM manual_samples ORDER BY id"):
        if (row[0], row[1], row[5]) not in seen:
            mine.execute("INSERT INTO manual_samples (at, seconds, filed, signature, note, by, source) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?)", row)
            added += 1
    return added


def _outcomes(mine: Connection, theirs: Connection) -> int:
    """The newer ticket check wins."""
    checked = dict(mine.execute("SELECT ticket_key, checked_at FROM ticket_outcomes"))
    added = 0
    for row in theirs.execute("SELECT ticket_key, signature, status, resolution, outcome, created, "
                              "resolved, checked_at FROM ticket_outcomes"):
        if row[0] not in checked or row[7] > checked[row[0]]:
            mine.execute("INSERT OR REPLACE INTO ticket_outcomes (ticket_key, signature, status, "
                         "resolution, outcome, created, resolved, checked_at) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", row)
            added += 1
    return added


def _probes(mine: Connection, theirs: Connection) -> int:
    """Copy the probe plans this database lacks. Returns how many were added."""
    seen = {(a, f) for a, f in mine.execute("SELECT at, flow FROM probe_plans")}
    added = 0
    for row in theirs.execute("SELECT at, flow, steps, linked, mutations, kinds "
                              "FROM probe_plans ORDER BY id"):
        if (row[0], row[1]) not in seen:
            mine.execute("INSERT INTO probe_plans (at, flow, steps, linked, mutations, kinds) "
                         "VALUES (?, ?, ?, ?, ?, ?)", row)
            added += 1
    return added


_OTHER_TABLES = (("runs", _runs), ("samples", _samples), ("outcomes", _outcomes),
                 ("probes", _probes), ("events", _events))


def merge_tables(mine: Connection, theirs: Connection) -> dict[str, int]:
    """Copy into `mine` what `theirs` has and it does not. Returns rows added per table.
    The caller holds both stores' locks and commits."""
    added = {"cases": _cases(mine, theirs), "decisions": _decisions(mine, theirs)}
    _undo_reopened(mine, theirs)  # after the decisions it may undo
    added.update((name, step(mine, theirs)) for name, step in _OTHER_TABLES)
    return added
