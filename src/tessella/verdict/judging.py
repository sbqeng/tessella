"""One verdict per cluster: rules first, the reader model last."""

from __future__ import annotations

from tessella.config import Settings
from tessella.investigate.gather import vision_reading
from tessella.llm import local as local_llm
from tessella.models import Case, Category, Verdict
from tessella.verdict import agent

_WARMED_ROLES = ("reader", "vision")


def judge(lead: Case, settings: Settings, use_model: bool, examples: str = "",
          rerun: bool = True) -> Verdict | None:
    """The verdict for one cluster: rules that need no model first, then the reader model. Safe to
    run in parallel."""
    if use_model:
        vision_reading(lead, settings)
    verdict = agent.heuristic(lead)
    if verdict is None and use_model:
        verdict = agent.decide(lead, settings, examples=examples, rerun=rerun)
    return verdict


def failed(exc: Exception) -> Verdict:
    """The verdict of a cluster whose investigation raised: unknown, with the reason."""
    return Verdict(category=Category.unknown, confidence=0.0,
                   root_cause=f"Not analysed: investigation failed "
                              f"({type(exc).__name__}: {str(exc)[:200]})")


def warm_models(settings: Settings) -> None:
    """Load local models before the first cluster needs them (Ollama only, no data sent)."""
    for role in _WARMED_ROLES:
        ms = settings.models.get(role)
        if ms is not None and not ms.is_cloud:
            local_llm.warm(ms, settings.network.allow)
