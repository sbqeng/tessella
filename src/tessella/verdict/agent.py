"""
Ask the configured model for a verdict, then enforce the evidence rule.
A verdict that cites no evidence, cites evidence that does not exist, or is below
min_confidence becomes `unknown` and is shown in the queue, never drafted.

The reader replies against a JSON schema (enforced by local servers), with one repair
retry. By default it classifies first and writes ticket fields in a second call, only for
product and test bugs. A verdict near min_confidence is sampled again and the majority wins.
"""

from __future__ import annotations

import contextlib
import json
from collections import Counter
from typing import Literal

from pydantic import BaseModel, create_model

from tessella import llm
from tessella.collect.findings import CERTAIN
from tessella.config import ModelSettings, Settings
from tessella.investigate import tools
from tessella.llm import DataClass, PolicyViolation
from tessella.models import Case, Category, EvidenceKind, Verdict
from tessella.safety.fail_open import contained, quietly
from tessella.verdict import prompts
from tessella.verdict.budget import Budget, BudgetExceeded
from tessella.verdict.pack import budget_chars

VOTE_TEMPERATURE = 0.7  # enough spread to show whether the first answer was a coin toss


def enforce(v: Verdict, case: Case, min_confidence: float) -> Verdict:
    """The evidence rule: cite real evidence, with enough confidence, or be `unknown`."""
    valid = [i for i in v.evidence_used if 0 <= i < len(case.evidence)]
    if not valid or v.confidence < min_confidence:
        return Verdict(category=Category.unknown, confidence=v.confidence,
                       root_cause=f"Not enough evidence: {v.root_cause}", evidence_used=valid,
                       agreement=v.agreement)
    return v.model_copy(update={"evidence_used": valid})


def parse(raw: str, case: Case, min_confidence: float) -> Verdict:
    """The verdict in a model's raw reply, checked by `enforce`. An unreadable reply is unknown."""
    try:
        data = json.loads(llm.outermost_json(raw))
        verdict = Verdict.model_validate(prompts.coerce(data))
    except ValueError:  # not JSON, or not a verdict (a ValidationError is a ValueError)
        return Verdict(category=Category.unknown, confidence=0.0, root_cause="Unparseable model reply")
    return enforce(verdict, case, min_confidence)


def _data_classes(case: Case):
    """The kinds of data the reader is sent for this case, for the data policy: evidence
    excerpts, plus the test file and the diff when they are in the evidence."""
    classes = [DataClass.evidence_excerpts]
    if any(e.kind == EvidenceKind.test_source for e in case.evidence):
        classes.append(DataClass.failing_test_file)
    if any(e.kind == EvidenceKind.git_diff for e in case.evidence):
        classes.append(DataClass.diff_hunk)
    return classes


def unsure(verdict: Verdict, reader: ModelSettings) -> bool:
    """Is the verdict unknown, or too close to the confidence floor to trust without asking again?"""
    return (verdict.category == Category.unknown
            or verdict.confidence < reader.min_confidence + reader.vote_margin)


def _choice_model(tools: list[str]) -> type[BaseModel]:
    """A reply schema whose `tool` may only be one of the offered tools, or done."""
    names = Literal.__getitem__((*tools, "done"))
    return create_model("ToolChoice", tool=(names, ...), argument=(str, ""), reason=(str, ""))


def _not_analysed(error: Exception) -> Verdict:
    """The verdict of a cluster the reader could not judge, saying why."""
    why = str(error) if isinstance(error, PolicyViolation) else \
        f"the reader model call failed ({type(error).__name__}: {str(error)[:200]})"
    return Verdict(category=Category.unknown, confidence=0.0, root_cause=f"Not analysed: {why}")


def _majority(first: Verdict, ballots: list[Verdict]) -> Verdict:
    """The majority category wins (the first answer on a tie); its confidence becomes the mean
    of the agreeing replies' confidence and the share that agreed."""
    counts = Counter(b.category for b in ballots)
    top = max(counts.values())
    winner = first.category if counts[first.category] == top else counts.most_common(1)[0][0]
    agreeing = [b for b in ballots if b.category == winner]
    agreement = len(agreeing) / len(ballots)
    mean_confidence = sum(b.confidence for b in agreeing) / len(agreeing)
    return agreeing[0].model_copy(update={"confidence": round((mean_confidence + agreement) / 2, 2),
                                          "agreement": round(agreement, 2)})


class _Reader:
    """One cluster judged by the reader role: the case, the settings, the reader's model, the
    step and token budget, and similar reviewed failures shown as examples."""

    def __init__(self, case: Case, settings: Settings, examples: str):
        self.case, self.settings, self.examples = case, settings, examples
        self.model = settings.models.reader
        self.budget = Budget(max_steps=self.model.max_steps_per_cluster
                             + 2 * max(0, self.model.investigate_steps))

    def ask(self, temperature: float = 0) -> tuple[Verdict | None, str]:
        """One verdict, counted against the budget: classification only (two-step) or
        everything (one-step). Returns the verdict (None if unreadable) and the raw reply."""
        pack = prompts.evidence_pack(self.case, budget_chars(self.model) - len(self.examples))
        if self.examples:
            pack = f"{pack}\n{self.examples}\n"
        system, schema = ((prompts.CLASSIFY_SYSTEM, prompts.Classification) if self.model.two_step
                          else (prompts.SYSTEM, prompts.FullVerdict))
        request = llm.Prompt(system, pack, _data_classes(self.case), temperature=temperature)
        reply, raw, tokens = llm.complete_json("reader", self.settings, request, schema, prompts.coerce)
        self.budget.spend(tokens)
        return (Verdict(**reply.model_dump()) if reply else None), raw

    def judge(self, rerun: bool) -> Verdict:
        """Ask, investigate while unsure, and vote: the reader's verdict, checked by `enforce`."""
        first, raw = self.ask()
        if first is None:
            return Verdict(category=Category.unknown, confidence=0.0,
                           root_cause=f"Unparseable model reply: {raw[:200]}")
        verdict = self.investigate(first, rerun)
        return enforce(self.vote(verdict), self.case, self.model.min_confidence)

    def vote(self, first: Verdict) -> Verdict:
        """Ask again when the first answer sits near the threshold, and let the majority win."""
        model = self.model
        if model.votes <= 1 or abs(first.confidence - model.min_confidence) > model.vote_margin:
            return first
        ballots = [first]
        with contextlib.suppress(BudgetExceeded):  # vote with the ballots we have
            for _ in range(model.votes - 1):
                ballot, _raw = self.ask(VOTE_TEMPERATURE)
                ballots += [ballot] if ballot is not None else []
        return first if len(ballots) == 1 else _majority(first, ballots)

    def investigate(self, verdict: Verdict, rerun: bool) -> Verdict:
        """While the reader is unsure, let it ask for one more piece of evidence at a time from
        a fixed menu (investigate/tools.py), then read everything again. Each round is two
        calls within the budget; every tool result is numbered evidence like the rest."""
        tried: list[str] = []
        used: set[str] = set()
        with contextlib.suppress(BudgetExceeded):
            for _ in range(self.model.investigate_steps):
                if not unsure(verdict, self.model):
                    break
                menu = {k: d for k, d in tools.available(self.case, self.settings, rerun).items()
                        if k not in used}
                step = self._ask_for_evidence(verdict, menu, tried) if menu else None
                if step is None:
                    break
                tool, found = step
                used.add(tool)
                if found:
                    verdict = self._read_again(verdict)
        return verdict

    def _ask_for_evidence(self, verdict: Verdict, menu: dict[str, str],
                          tried: list[str]) -> tuple[str, bool] | None:
        """Ask which tool to run next, run it, and note what it found. Returns the tool used
        and whether it added evidence, or None when the reader is done."""
        system = prompts.INVESTIGATE_SYSTEM.format(menu="\n".join(f"- {k}: {d}" for k, d in menu.items()))
        prompt = prompts.investigate_prompt(prompts.evidence_pack(self.case, budget_chars(self.model)),
                                            verdict.category, verdict.confidence, verdict.root_cause, tried)
        choice, _raw, tokens = llm.complete_json(
            "reader", self.settings, llm.Prompt(system, prompt, _data_classes(self.case)), _choice_model(list(menu)))
        self.budget.spend(tokens)
        if choice is None or choice.tool == "done":
            return None
        found = tools.run(choice.tool, choice.argument, self.case, self.settings)
        if found is None:
            tried.append(f"{choice.tool}({choice.argument!r}) found nothing")
            return choice.tool, False
        self.case.evidence.append(found)
        tried.append(f"{choice.tool}({choice.argument!r}) added evidence [{len(self.case.evidence) - 1}]")
        return choice.tool, True

    def _read_again(self, verdict: Verdict) -> Verdict:
        """The reader's verdict with the new evidence, or the one before if the reply is unreadable."""
        again, _raw = self.ask()
        return again if again is not None else verdict

    def ticket_fields(self, verdict: Verdict) -> Verdict:
        """Second step: the ticket fields, written from the cited evidence and the diagnosis.
        A failed call or a spent budget leaves them empty; draft.ticket fills explicit fallbacks."""
        prompt = prompts.ticket_prompt(prompts.evidence_pack(self.case, budget_chars(self.model)),
                                       verdict.category, verdict.root_cause)

        def ask() -> prompts.TicketFields | None:
            """The reader's ticket fields, counted against the budget."""
            request = llm.Prompt(prompts.TICKET_SYSTEM, prompt, _data_classes(self.case))
            fields, _raw, tokens = llm.complete_json("reader", self.settings, request,
                                                     prompts.TicketFields, prompts.coerce)
            self.budget.spend(tokens)
            return fields

        fields = quietly("writing the ticket fields", ask, None)
        return verdict.model_copy(update=fields.model_dump()) if fields else verdict


def decide(case: Case, settings: Settings, examples: str = "", rerun: bool = True) -> Verdict:
    """Ask the reader role. The evidence pack holds redacted log and stack excerpts (and the
    failing test's source), so a cloud reader is refused unless the data policy lets them leave."""
    model = settings.models.reader
    reader = _Reader(case, settings, examples)
    # Server down, timeout, no model, a policy refusal: unknown, for this cluster only.
    verdict = contained(lambda: reader.judge(rerun), _not_analysed)
    if model.two_step and verdict.category in (Category.product_bug, Category.test_bug):
        verdict = reader.ticket_fields(verdict)
    return verdict


def heuristic(case: Case) -> Verdict | None:
    """Cheap rules that need no model, applied before decide()."""
    reruns = [e for e in case.evidence if e.kind == "rerun"]
    if reruns and "flaky" in reruns[-1].summary:
        return Verdict(category=Category.flaky, confidence=0.9,
                       root_cause=reruns[-1].summary, evidence_used=[case.evidence.index(reruns[-1])])
    if any(e.kind == "preflight" for e in case.evidence):
        idx = next(i for i, e in enumerate(case.evidence) if e.kind == "preflight")
        return Verdict(category=Category.environment, confidence=0.9,
                       root_cause=case.evidence[idx].summary, evidence_used=[idx])
    return _certain_finding(case)


_EXPECTED = {
    "server_error": "The API answers with a 4xx validation error (or success), never a 5xx.",
    "state_check": "A resource the API created or deleted is found, or gone, as the API said.",
    "authz": "The request is refused (401/403) and no other user's data is returned.",
}


def _certain_finding(case: Case) -> Verdict | None:
    """An imported Schemathesis finding whose check leaves no doubt (a 5xx, a broken
    create/delete, another user's data) or a ZAP alert a person already confirmed in ZAP:
    a product bug without asking a model. Everything else imported goes to the reader."""
    if case.origin != "probe_finding":
        return None
    for i, e in enumerate(case.evidence):
        if e.kind != "probe_replay" or not e.ref:
            continue
        oracles = set(e.ref.removeprefix("schemathesis:").split(",")) \
            if e.ref.startswith("schemathesis:") else set()
        confirmed = e.ref.startswith("zap:") and e.ref.endswith("confidence=4")
        sure = sorted(oracles & CERTAIN)
        if sure or confirmed:
            return Verdict(category=Category.product_bug, confidence=0.9,
                           root_cause=e.summary, evidence_used=[i],
                           actual_result=case.message,
                           expected_result=_EXPECTED.get(sure[0], "") if sure else "",
                           steps_to_reproduce=case.reproduce)
    return None
