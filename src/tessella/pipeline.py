"""One triage, from the reports to ticket drafts.

The steps, in order: read the reports into Cases, group the cases that are the same failure,
recall what the team already decided about each group, gather evidence for the rest (re-runs,
logs, the test's source, the code diff), ask the model for a verdict that cites that evidence,
and write a ticket draft where the verdict calls for one. Evidence is gathered before any model
runs, so every verdict can be checked against it.
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from tessella import llm
from tessella.board import recall as board_recall
from tessella.board.adapters import board_for
from tessella.board.duplicates import jira_duplicates
from tessella.cluster import cluster
from tessella.collect import collect_cases, collect_flows
from tessella.collect.findings import at_least
from tessella.config import Settings
from tessella.draft import fixer_agent
from tessella.draft.patch import fix
from tessella.draft.ticket import duplicates_block, keep_edits, patch_block, ticket
from tessella.investigate import gather
from tessella.investigate.git_diff import head
from tessella.memory import decisions_file, recheck
from tessella.memory.recall import SimilarRecall, recall
from tessella.memory.store import RunRecord, Store
from tessella.models import Case, Category, Decision, Flow, Origin, Verdict
from tessella.safety.fail_open import contained, quietly
from tessella.verdict import judging


@dataclass
class RunResult:
    """What one triage found: the failures, their clusters, and what was recalled, reopened or
    not reached."""

    cases: list[Case] = field(default_factory=list)
    clusters: dict[str, list[Case]] = field(default_factory=dict)
    flows: list[Flow] = field(default_factory=list)
    recalled: int = 0
    # signature -> the earlier decision it was recalled from (recalled clusters only)
    decisions: dict[str, Decision] = field(default_factory=dict)
    # signature -> issues already in Jira that read like its new draft (see board/duplicates)
    jira_matches: dict[str, list[dict]] = field(default_factory=dict)
    # signature -> an approval that filed nothing (no board then), now judged again
    reopened: dict[str, Decision] = field(default_factory=dict)
    # signature -> (earlier runs this failure appeared in, earlier runs looked at)
    history: dict[str, tuple[int, int]] = field(default_factory=dict)
    used_model: bool = True
    board_checked: bool = False  # the board itself was asked which failures it already has
    out_of_time: int = 0  # clusters the model did not reach within the time limit


_DRAFTED = (Category.product_bug, Category.test_bug, Category.flaky)
_REOPENS = (Category.product_bug, Category.test_bug)


def _stands(result: RunResult, members: list[Case], past: Decision, prior: Case | None) -> None:
    """A recalled decision: the failure keeps its earlier verdict and draft."""
    result.recalled += 1
    result.decisions[members[0].signature] = past
    note = (f"Already filed as {past.ticket_key}." if past.ticket_key and not past.by else
            f"Already {past.action}"
            + (f" as {past.reason}" if past.reason else "")
            + (f" → {past.ticket_key}" if past.ticket_key else "")
            + f" on {past.at:%Y-%m-%d}.")
    for c in members:
        if prior and prior.verdict:
            # Keep the real classification (e.g. product_bug) and draft; just note it was judged.
            c.verdict = prior.verdict.model_copy(
                update={"root_cause": f"{note} {prior.verdict.root_cause}"})
            c.draft = prior.draft
        else:
            c.verdict = Verdict(category=Category.unknown, confidence=1.0, root_cause=note)


def _history(store: Store, signatures, last: int = 20) -> dict[str, tuple[int, int]]:
    """How often each failure showed up in the runs before this one. Nice to have: a store
    that cannot answer costs only this column."""
    recent = quietly("reading run history", lambda: store.runs()[-last:], [])
    runs = [run["detail"] if isinstance(run["detail"], dict) else {} for run in recent]
    return {signature: (sum(signature in detail for detail in runs), len(runs))
            for signature in signatures}


def _record_run(store: Store, result: RunResult, duration_s: float | None = None,
                model_s: float | None = None, git_commit: str | None = None) -> None:
    """Remember this run for `tessella report`. History is a nice-to-have: a failure to
    write it must never fail a triage (or a CI build)."""
    drafted = sum(1 for members in result.clusters.values() if members[0].draft)
    quietly("recording the run", lambda: store.record_run(RunRecord(
        failures=len(result.cases), clusters=len(result.clusters), recalled=result.recalled,
        drafted=drafted, detail={sig: len(members) for sig, members in result.clusters.items()},
        duration_s=duration_s, model_s=model_s, git_commit=git_commit)), None)


def _jira_duplicates(lead: Case, settings: Settings, use_model: bool) -> list[dict]:
    """Issues already in Jira that read like this drafted failure. Fails open."""
    return quietly("duplicate search", lambda: jira_duplicates(lead, settings, use_model), [])


def _note_duplicates(draft, issues: list[dict]) -> None:
    """List near-duplicate Jira issues on the draft, for the reviewer and in the filed body."""
    if not issues:
        return
    draft.jira_matches = issues
    draft.possible_duplicates += [i["key"] for i in issues if i["key"] not in draft.possible_duplicates]
    draft.body += duplicates_block(draft)


def _collect(settings: Settings) -> list[Case]:
    """This run's failures, and the imported probe findings severe enough to judge."""
    return [c for c in collect_cases(settings.inputs.reports, settings.redact)
            if c.origin != Origin.probe_finding or at_least(c.severity, settings.probe.min_severity)]


def _verdict_for(case: Case, lead: Case, verdict: Verdict | None) -> Verdict | None:
    """The cluster's verdict as one of its cases carries it. Only the lead was investigated and
    the verdict's evidence numbers point into the lead's pack, so the other cases cite none."""
    if verdict is None or case is lead:
        return verdict
    return verdict.model_copy(update={"evidence_used": []})


class _Triage:
    """One triage, in stages: recall what was decided, gather evidence one cluster at a time,
    judge (in parallel), then draft and save. State shared by the stages lives here."""

    def __init__(self, settings: Settings, rerun: bool, use_model: bool, ask_board: bool,
                 minutes: float | None):
        self.settings, self.rerun, self.use_model, self.ask_board = settings, rerun, use_model, ask_board
        self.started, self.model_before = time.monotonic(), llm.model_seconds()
        self.deadline = None if minutes is None else self.started + minutes * 60
        self.store = Store(settings.storage.path)
        self.verdicts: dict[str, Verdict | None] = {}
        self.rechecks: dict[str, Decision] = {}
        self.memory: SimilarRecall | None = None
        self.result = RunResult()

    def run(self) -> RunResult:
        """Run every stage and return what the triage found."""
        settings, store = self.settings, self.store
        decisions_file.load(settings, store)
        cases = _collect(settings)
        clusters = cluster(cases)
        self.result = RunResult(
            cases=cases, clusters=clusters, flows=collect_flows(settings.inputs.traces, settings.redact),
            used_model=self.use_model, history=_history(store, clusters),
            board_checked=self.ask_board and board_recall.can_ask_board(board_for(settings)))
        todo = [members for members in clusters.values() if not self._recalled(members)]
        self.memory = SimilarRecall.open(settings) if self.use_model else None
        todo, gathered = self._gather(todo)
        self._judge(gathered)
        for members in todo:
            contained(lambda: self._conclude(members),
                      lambda error: self._conclusion_failed(members, error))
        _record_run(store, self.result, duration_s=time.monotonic() - self.started,
                    model_s=llm.model_seconds() - self.model_before, git_commit=head(settings.inputs.repo))
        return self.result

    def _in_time(self) -> bool:
        """Is there time left to ask the model (see `minutes`)?"""
        return self.deadline is None or time.monotonic() < self.deadline

    def _prior(self, lead: Case) -> Case | None:
        """The stored case: by id, or by signature for a test that moved or was renamed."""
        return self.store.get_case(lead.id) or self.store.case_with_signature(lead.signature)

    def _forget(self, signature: str) -> None:
        """Drop the decision on this failure, in the store and the decisions file."""
        self.store.forget(signature)
        decisions_file.remove(self.settings, signature)

    def _recalled(self, members: list[Case]) -> bool:
        """True when an earlier decision stands for this cluster, so it is not judged again."""
        s, lead = self.settings, members[0]
        past = recall(lead, self.store)
        if past is not None and board_recall.ticket_gone(s, past):
            self._forget(lead.signature)  # the filed ticket was deleted; re-surface for re-approval
            past = None
        if past is not None and board_recall.filed_nothing(s, past):
            self._forget(lead.signature)  # approved with no board: judge it afresh, file on approval
            self.result.reopened[lead.signature] = past
            past = None
        if past is None and self.ask_board:
            past = board_recall.filed_on_board(s, lead.signature)
        if past is None:
            return False
        if recheck.worth_rechecking(s, past, self.use_model):
            self.rechecks[lead.signature] = past  # judged again if there is anything new
            return False
        _stands(self.result, members, past, self._prior(lead))  # recall never re-saves
        return True

    def _gather(self, todo: list[list[Case]]) -> tuple[list[list[Case]], list[list[Case]]]:
        """Evidence first, one cluster at a time (re-runs share the environment). Returns the
        clusters still to conclude and those ready for the model."""
        green = self.settings.inputs.green_ref or self.store.last_green_commit()
        problems = gather.environment_problems(self.settings) if todo else []
        remaining, gathered = [], []
        for members in todo:
            ready = contained(lambda: self._gather_one(members, green, problems),
                              lambda error: self._failed(members, error))
            if ready is not None:
                remaining.append(members)
            if ready:
                gathered.append(members)
        return remaining, gathered

    def _gather_one(self, members: list[Case], green: str | None, problems: list) -> bool | None:
        """Gather one cluster's evidence. True: ready for the model. None: an earlier rejection
        stands and the cluster is done."""
        gather.gather(members[0], self.settings, self.rerun, green, problems)
        if self._nothing_new(members):
            return None
        if self.memory:
            self.memory.recall(members[0], self.settings, self.store)
        return True

    def _failed(self, members: list[Case], error: Exception) -> bool:
        """A cluster whose investigation raised: it is concluded as unknown, with the reason."""
        self.verdicts[members[0].signature] = judging.failed(error)
        return False

    def _nothing_new(self, members: list[Case]) -> bool:
        """A rejected failure back with the same evidence: the rejection stands. With new
        evidence, the rejection becomes evidence itself."""
        lead = members[0]
        past = self.rechecks.get(lead.signature)
        if past is None:
            return False
        prior = self._prior(lead)
        seen = prior and (prior.recheck_fingerprint or recheck.fingerprint(prior))
        if seen == recheck.fingerprint(lead):
            _stands(self.result, members, past, prior)
            return True
        lead.evidence.append(recheck.rejection(past, lead.signature))
        return False

    def _judge(self, gathered: list[list[Case]]) -> None:
        """The model, up to `parallel` clusters at once."""
        if self.use_model and gathered:
            judging.warm_models(self.settings)
        workers = max(1, self.settings.models.reader.parallel)
        if workers == 1:
            self.verdicts.update(self._judge_one(m) for m in gathered)
            return
        with ThreadPoolExecutor(max_workers=workers) as pool:
            self.verdicts.update(pool.map(self._judge_one, gathered))

    def _judge_one(self, members: list[Case]) -> tuple[str, Verdict | None]:
        """The verdict for one cluster, or `failed` with the reason if judging raised. Safe to
        run in parallel."""
        lead = members[0]
        examples = self.memory.examples.get(lead.signature, "") if self.memory else ""
        ask = self.use_model and self._in_time()
        verdict = contained(lambda: judging.judge(lead, self.settings, ask, examples, self.rerun),
                            judging.failed)
        if self.use_model and not ask and verdict is None:
            self.result.out_of_time += 1
        return lead.signature, verdict

    def _conclude(self, members: list[Case]) -> None:
        """Give a cluster its verdict, draft the ticket for bugs and flaky tests, and save it."""
        signature = members[0].signature
        verdict = self.verdicts.get(signature)
        if signature in self.rechecks and not self._reopened(members, verdict):
            return
        patch = self._patch(members[0], verdict)
        duplicates = self.memory.duplicates.get(signature) if self.memory else None
        in_jira: list[dict] = []
        for case in members:
            gather.keep_screenshots(case, self.settings)
            case.verdict = _verdict_for(case, members[0], verdict)
            # Bugs and flaky tests always get a draft for a person to review; nothing is filed
            # without approval. environment/test_data/unknown get none (see CLAUDE.md).
            if verdict and verdict.category in _DRAFTED:
                case.draft = ticket(case, duplicates)
                if case is members[0]:
                    in_jira = self._in_jira(case)  # one search per cluster, of the lead's draft
                self._finish_draft(case, in_jira, patch)
            self.store.save_case(case)
        if self.memory:  # the index is derived data, never worth a failed run
            quietly("updating the memory index", lambda: self.memory.remember(members[0]), None)

    def _conclusion_failed(self, members: list[Case], error: Exception) -> None:
        """A cluster whose draft or save raised: saved as unknown with the reason and no draft,
        so one cluster never stops the triage."""
        for case in members:
            case.verdict, case.draft = judging.failed(error), None
            self.store.save_case(case)

    def _reopened(self, members: list[Case], verdict: Verdict | None) -> bool:
        """A rejected failure judged again: back to the queue if it is now a bug, else the
        rejection stands until the evidence changes again."""
        signature = members[0].signature
        past = self.rechecks[signature]
        if verdict and verdict.category in _REOPENS:
            self.store.reopen(signature, past)  # new evidence: a person decides again
            decisions_file.remove(self.settings, signature)
            self.result.reopened[signature] = past
            for c in members:
                c.reopened_from = recheck.said(past)
            return True
        prior = self._prior(members[0])
        _stands(self.result, members, past, prior)
        if prior and verdict:  # not asked again until the evidence changes again
            prior.recheck_fingerprint = recheck.fingerprint(members[0])
            self.store.save_case(prior)
        return False

    def _patch(self, lead: Case, verdict: Verdict | None):
        """A checked fix: for a test bug from the fixer, for a product bug from the fixer
        agent. Both re-run tests, so they run here, one cluster at a time."""
        s = self.settings
        if not (self.use_model and self._in_time() and s.models.fixer is not None and verdict):
            return None
        if verdict.category == Category.test_bug:
            return fix(lead, s, self.rerun)
        if verdict.category == Category.product_bug and self.rerun and s.fix.product:
            return fixer_agent.run(lead, s)
        return None

    def _in_jira(self, lead: Case) -> list[dict]:
        """Issues in Jira that read like this draft, remembered on the result."""
        found = _jira_duplicates(lead, self.settings, self.use_model)
        if found:
            self.result.jira_matches[lead.signature] = found
        return found

    def _finish_draft(self, case: Case, in_jira: list[dict], patch) -> None:
        """Add possible duplicates and a checked fix to a draft, and keep a reviewer's earlier
        edits."""
        _note_duplicates(case.draft, in_jira)
        if patch:
            case.draft.patch, case.draft.patch_status = patch
            case.draft.body += patch_block(case.draft, case.verdict.category)
        earlier = self.store.get_case(case.id)
        if earlier and earlier.signature == case.signature and earlier.draft and earlier.draft.original:
            keep_edits(case, earlier.draft)  # a re-run never overwrites a reviewer's words


def triage(settings: Settings, rerun: bool = True, use_model: bool = True,
           ask_board: bool = False, minutes: float | None = None) -> RunResult:
    """`ask_board` also checks the board for each failure (see board_recall.filed_on_board);
    `minutes` stops asking the model after that long, leaving the remaining failures not judged."""
    return _Triage(settings, rerun, use_model, ask_board, minutes).run()
