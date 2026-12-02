"""Underlyings: what the market settles on.

Each market exposes:
  describe()          public description (never contains the answer)
  private_info(i)     what player #i privately sees (or None)
  reveal_next()       reveal one batch of public info; returns a dict or None
  public_state()      everything revealed so far
  final_state()       full disclosure at settlement
  value               settlement value
"""
from __future__ import annotations

import random

from .questions import QUESTIONS

RANKS = {1: "A", 11: "J", 12: "Q", 13: "K"}
SUITS = ["♠", "♥", "♦", "♣"]


def card_label(value: int, suit: int) -> str:
    return f"{RANKS.get(value, str(value))}{SUITS[suit]}"


class RandomSumMarket:
    """Sum of N cards (drawn without replacement from a 52-card deck, A=1 … K=13) or N dice."""

    kind = "random"

    def __init__(self, source: str, count: int, sides: int, reveal_per_phase: int, private_hints: bool,
                 rng: random.Random):
        self.source = source
        self.count = count
        self.sides = sides
        self.reveal_per_phase = reveal_per_phase
        self.private_hints = private_hints
        if source == "cards":
            deck = [(v, s) for v in range(1, 14) for s in range(4)]
            self.items = [{"value": v, "label": card_label(v, s), "suit": s} for v, s in rng.sample(deck, count)]
        else:
            self.items = [{"value": v, "label": str(v)} for v in (rng.randint(1, sides) for _ in range(count))]
        # Reveal order is random and independent from private assignment.
        self.reveal_order = list(range(count))
        rng.shuffle(self.reveal_order)
        self.revealed: list[int] = []
        self._hint_order = list(range(count))
        rng.shuffle(self._hint_order)
        self.value = sum(it["value"] for it in self.items)

    def describe(self) -> dict:
        if self.source == "cards":
            title = f"Sum of {self.count} cards"
            detail = "Drawn from one 52-card deck without replacement. A=1, J=11, Q=12, K=13."
        else:
            title = f"Sum of {self.count} {self.sides}-sided dice"
            detail = f"Each die shows 1–{self.sides} with equal probability."
        return {"kind": self.kind, "source": self.source, "title": title, "detail": detail,
                "count": self.count, "unit": ""}

    def private_info(self, player_index: int) -> dict | None:
        if not self.private_hints:
            return None
        i = self._hint_order[player_index % self.count]
        return {"type": "item", "slot": i, **self.items[i]}

    def reveal_next(self) -> dict | None:
        start = len(self.revealed)
        # Always keep at least one item hidden until settlement.
        batch = self.reveal_order[start:min(start + self.reveal_per_phase, self.count - 1)]
        if not batch:
            return None
        self.revealed.extend(batch)
        return {"type": "items", "items": [{"slot": i, **self.items[i]} for i in batch]}

    def reveal_rest(self) -> dict | None:
        """Closing period: turn over everything still hidden, so the last item can be digested before settlement."""
        batch = [i for i in self.reveal_order if i not in self.revealed]
        if not batch:
            return None
        self.revealed.extend(batch)
        return {"type": "items", "items": [{"slot": i, **self.items[i]} for i in batch]}

    def public_state(self) -> dict:
        return {"revealed": [{"slot": i, **self.items[i]} for i in self.revealed],
                "revealed_sum": sum(self.items[i]["value"] for i in self.revealed)}

    def final_state(self) -> dict:
        return {"items": [{"slot": i, **it} for i, it in enumerate(self.items)], "value": self.value}


class FermiMarket:
    """Estimation question. Hints are revealed one per phase."""

    kind = "fermi"

    def __init__(self, question: str, answer: float, unit: str, hints: list[str], category: str = "",
                 note: str = "", bounds: list | None = None):
        self.question = question
        self.bounds = bounds or [(None, None)] * len(hints)  # numeric meaning of each hint, for bots
        self.value = answer
        self.unit = unit
        self.hints = hints
        self.category = category
        self.note = note
        self.revealed = 0

    @classmethod
    def from_bank(cls, rng: random.Random, category: str, exclude: set[int]) -> tuple["FermiMarket", int]:
        pool = [i for i, q in enumerate(QUESTIONS) if (category in ("", "all") or q["category"] == category)]
        fresh = [i for i in pool if i not in exclude] or pool
        idx = rng.choice(fresh)
        q = QUESTIONS[idx]
        return cls(q["q"], q["answer"], q.get("unit", ""), list(q.get("hints", [])), q["category"],
                   q.get("note", ""), list(q.get("bounds", []))), idx

    def describe(self) -> dict:
        return {"kind": self.kind, "title": self.question, "detail": self.category, "unit": self.unit,
                "hint_count": len(self.hints)}

    def private_info(self, player_index: int) -> dict | None:
        return None

    def reveal_next(self) -> dict | None:
        if self.revealed >= len(self.hints):
            return None
        self.revealed += 1
        return {"type": "hint", "hint": self.hints[self.revealed - 1]}

    def reveal_rest(self) -> dict | None:
        """Closing period: any hint not yet shown (normally none: the last one opens the final phase)."""
        rest = self.hints[self.revealed:]
        if not rest:
            return None
        self.revealed = len(self.hints)
        return {"type": "hint", "hint": "; ".join(rest)}

    def public_state(self) -> dict:
        return {"hints": self.hints[: self.revealed]}

    def final_state(self) -> dict:
        return {"value": self.value, "hints": self.hints, "note": self.note}
