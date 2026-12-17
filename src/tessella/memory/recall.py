"""
Recall: has the team already judged this signature, or one like it?
Exact signature match first (cheap, certain, and it skips the investigation). Then, with an
`embedder` model configured, embedding similarity (memory.vectors) for near-duplicates: a
failure whose signature changed (a refactor moved the line) but that reads like one the team
already decided. A similar match never skips anything: it becomes cited evidence and a
possible duplicate on the draft, and the most similar reviewed failures are shown to the
reader as calibration examples.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from tessella import llm
from tessella.config import Settings
from tessella.llm import DataClass
from tessella.memory.store import Store
from tessella.memory.vectors import VectorIndex, text_for
from tessella.models import Case, Decision, Evidence, EvidenceKind
from tessella.safety.fail_open import quietly


def recall(case: Case, store: Store) -> Decision | None:
    """Return the most recent decision for this signature, if any."""
    return store.last_decision(case.signature)


@dataclass
class Similar:
    """An earlier failure that reads like this one, its decision, and how similar it is (0 to 1)."""

    case: Case  # the earlier failure, as it was stored (with its verdict)
    decision: Decision
    similarity: float


NEAREST = 10  # how many of the most similar earlier failures are looked at


def similar_decided(vector: list[float], case: Case, store: Store, index, model: str) -> list[Similar]:
    """Earlier failures with a recorded decision, most similar first."""
    out = []
    for signature, case_id, sim in index.nearest(vector, model, k=NEAREST, exclude=case.signature):
        decision = store.last_decision(signature)
        prior = store.get_case(case_id) if decision else None
        if decision and prior:
            out.append(Similar(prior, decision, sim))
    return out


def _outcome(d: Decision) -> str:
    """What became of an earlier decision, in words: approved as KAN-7, rejected as flaky."""
    if d.action == "approve":
        return "approved" + (f" as {d.ticket_key}" if d.ticket_key else "")
    return "rejected" + (f" as {d.reason}" if d.reason else "")


def duplicate_evidence(matches: list[Similar], threshold: float) -> Evidence | None:
    """Evidence that this failure reads like one already decided, above `threshold`."""
    if not matches or matches[0].similarity < threshold:
        return None
    m = matches[0]
    v = m.case.verdict
    lines = [f"Earlier failure: {m.case.title}", f"Message: {m.case.message}"]
    if v:
        lines.append(f"Its verdict: {v.category}. {v.root_cause}")
    excerpt = "\n".join(lines)
    return Evidence(kind=EvidenceKind.memory,
                    summary=f"Reads like a failure the team {_outcome(m.decision)} on "
                            f"{m.decision.at:%Y-%m-%d} (similarity {m.similarity:.2f})",
                    excerpt=excerpt, ref=m.case.signature)


def examples_text(matches: list[Similar], k: int, threshold: float) -> str:
    """The reviewed failures most like this one, for the reader's prompt. They are how the
    team judged similar cases, not evidence about this one, so they carry no numbers."""
    picked = [m for m in matches if m.similarity >= threshold][:k]
    if not picked:
        return ""
    lines = ["Similar failures your team already reviewed (for calibration only; do not cite):"]
    for m in picked:
        v = m.case.verdict
        lines.append(f"- {m.case.title}: {m.case.message[:200]}")
        if v:
            lines.append(f"  model said {v.category}: {v.root_cause[:200]}")
        lines.append(f"  team {_outcome(m.decision)}")
    return "\n".join(lines)


def duplicate_keys(matches: list[Similar], threshold: float) -> list[str]:
    """The tickets of earlier failures similar enough to count as possible duplicates."""
    return [m.decision.ticket_key for m in matches
            if m.similarity >= threshold and m.decision.ticket_key]


@dataclass
class SimilarRecall:
    """Near-duplicate recall and few-shot examples for one triage, when an embedder role is
    configured. Fails open: memory only ever adds evidence."""

    index: VectorIndex
    model: str
    vectors: dict[str, list[float]] = field(default_factory=dict)
    examples: dict[str, str] = field(default_factory=dict)
    duplicates: dict[str, list[str]] = field(default_factory=dict)

    @classmethod
    def open(cls, settings: Settings) -> SimilarRecall | None:
        """Recall for one triage, or None when no embedder role is set up."""
        ms = settings.models.embedder
        if ms is None:
            return None
        return cls(VectorIndex(settings.memory.path), f"{ms.provider}/{ms.name}")

    def recall(self, lead: Case, settings: Settings, store: Store) -> None:
        """Embed the lead, cite a near-duplicate decision, pick examples. An embedder that is
        down changes nothing else."""
        vectors = quietly("embedding the failure",
                          lambda: llm.embed(settings, [text_for(lead)], [DataClass.evidence_excerpts]), None)
        if not vectors:
            return
        vector = vectors[0]
        self.vectors[lead.signature] = vector
        m = settings.memory
        matches = similar_decided(vector, lead, store, self.index, self.model)
        ev = duplicate_evidence(matches, m.similar_threshold)
        if ev:
            lead.evidence.append(ev)
        self.examples[lead.signature] = examples_text(matches, m.examples, m.example_threshold)
        self.duplicates[lead.signature] = duplicate_keys(matches, m.similar_threshold)

    def remember(self, lead: Case) -> None:
        """Add the lead's vector to the index, so later failures can be compared with it."""
        vector = self.vectors.get(lead.signature)
        if vector:
            self.index.add(lead.signature, lead.id, vector, self.model)
