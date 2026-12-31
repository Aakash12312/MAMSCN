"""Budgets and the evidence ledger.

An investigation stops for one of three reasons: it concluded, it ran out of
budget, or it decided it could not conclude. All three are normal outcomes and
all three are recorded; an investigation that silently loops is not.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Budget:
    """Hard ceilings for one investigation."""
    max_tool_calls: int = 12
    max_turns: int = 8
    max_tokens: int = 60_000
    max_seconds: float = 300.0
    # A tool that keeps failing is not progress; stop asking.
    max_tool_errors: int = 5


class BudgetExceeded(RuntimeError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass
class Spend:
    """What an investigation has used so far. Also the cost record."""
    tool_calls: int = 0
    turns: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    tool_errors: int = 0
    started_at: float = field(default_factory=time.monotonic)

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    @property
    def elapsed_seconds(self) -> float:
        return time.monotonic() - self.started_at

    def check(self, budget: Budget) -> None:
        """Raise if any ceiling is reached. Called before each step."""
        if self.tool_calls >= budget.max_tool_calls:
            raise BudgetExceeded(f"tool call budget reached ({budget.max_tool_calls})")
        if self.turns >= budget.max_turns:
            raise BudgetExceeded(f"turn budget reached ({budget.max_turns})")
        if self.total_tokens >= budget.max_tokens:
            raise BudgetExceeded(f"token budget reached ({budget.max_tokens})")
        if self.elapsed_seconds >= budget.max_seconds:
            raise BudgetExceeded(f"time budget reached ({budget.max_seconds}s)")
        if self.tool_errors >= budget.max_tool_errors:
            raise BudgetExceeded(f"too many failed tool calls ({budget.max_tool_errors})")

    def as_dict(self) -> dict[str, Any]:
        return {
            "tool_calls": self.tool_calls,
            "turns": self.turns,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.total_tokens,
            "tool_errors": self.tool_errors,
            "elapsed_seconds": round(self.elapsed_seconds, 2),
        }


@dataclass
class EvidenceItem:
    """One thing a tool actually returned.

    `ref` is what a claim must cite. Nothing else counts as evidence: if a
    conclusion cites something absent from this ledger, the model invented it,
    and the verification step catches exactly that.
    """
    ref: str
    kind: str                      # metric | event | document | topology | incident
    tool: str
    description: str
    detail: dict[str, Any] = field(default_factory=dict)


class EvidenceLedger:
    def __init__(self) -> None:
        self._items: dict[str, EvidenceItem] = {}
        self._order: list[str] = []

    def add(self, item: EvidenceItem) -> None:
        if item.ref not in self._items:
            self._order.append(item.ref)
        self._items[item.ref] = item

    def __contains__(self, ref: str) -> bool:
        return ref in self._items

    def __len__(self) -> int:
        return len(self._items)

    def refs(self) -> list[str]:
        return list(self._order)

    def get(self, ref: str) -> EvidenceItem | None:
        return self._items.get(ref)

    def items(self) -> list[EvidenceItem]:
        return [self._items[r] for r in self._order]

    def catalogue(self) -> str:
        """The list of citable refs, shown to the model before it reports."""
        if not self._items:
            return "(no evidence was gathered)"
        return "\n".join(
            f"- {item.ref} ({item.kind}): {item.description}"
            for item in self.items()
        )
