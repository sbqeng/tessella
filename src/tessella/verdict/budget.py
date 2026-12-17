"""Step and token budgets per cluster, so a run can never run away (important in CI)."""

from __future__ import annotations

from dataclasses import dataclass


class BudgetExceeded(RuntimeError):
    """The investigation used more steps or tokens than its budget allows."""

    pass


@dataclass
class Budget:
    """A limit on how many model steps and tokens one cluster's investigation may use."""

    max_steps: int = 8
    max_tokens: int = 50_000
    steps: int = 0
    tokens: int = 0

    def spend(self, tokens: int = 0) -> None:
        """Count one step and its tokens. Raises BudgetExceeded when the budget runs out."""
        self.steps += 1
        self.tokens += tokens
        if self.steps > self.max_steps or self.tokens > self.max_tokens:
            raise BudgetExceeded(f"steps={self.steps} tokens={self.tokens}")
