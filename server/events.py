"""News-driven stock: a fictional company's stock, valued between 0 and 100.

It starts at 50. Each phase has one or more news items. During the phase each item pops up at a
random moment with its *expected* effect (a range, a percentage range, odds, or how likely a rumour
is to be true). When the phase ends, the actual effect of each of that phase's items is announced.
If the host skips ahead, the phase's remaining items come out at once, already with their effects.

Nobody is shown the resulting value: players work it out from the effects. Effects apply in order
and the value is kept between 0 and 100 after each one. Settlement = the value after all the news.

  add      a fixed move, announced as a range: +4 to +9
  mult     a percentage move: ×1.05 to ×1.12
  gamble   two outcomes with known odds: 40% +14 / 60% −8
  rumour   true with some probability; only then does it move the value
"""
from __future__ import annotations

import random
from dataclasses import dataclass

BASE = 50.0
LO, HI = 0.0, 100.0
COMPANY = "Kestrel Dynamics"  # fictional

RATES = {"low": (1, 1), "mid": (1, 2), "high": (2, 2)}  # news items per phase (min, max)
KIND_WEIGHTS = (("add", 0.42), ("mult", 0.26), ("gamble", 0.20), ("rumour", 0.12))

ADD_GOOD = [  # (headline, low, high) in points
    ("New product launch is a hit; pre-orders sell out", 4, 9),
    ("Wins a large long-term contract", 4, 10),
    ("Key patent granted, widening its moat", 3, 7),
    ("Added to a major stock index", 2, 5),
    ("Receives government subsidies and tax breaks", 2, 5),
    ("Announces a share buyback", 3, 6),
]
ADD_BAD = [
    ("Chief executive resigns without warning", -8, -3),
    ("Largest customer ends the partnership", -9, -4),
    ("Quality problems found in its products", -7, -3),
    ("Raw material costs jump, squeezing margins", -5, -2),
    ("Loses a lawsuit and must pay damages", -8, -3),
    ("Fire at a warehouse destroys a month of stock", -6, -3),
]
MULT_GOOD = [  # (headline, low factor, high factor)
    ("Quarterly earnings far above expectations", 1.08, 1.20),
    ("Main competitor recalls its flagship product", 1.06, 1.15),
    ("Expands into three new countries", 1.05, 1.12),
    ("Signs an exclusive deal with a global retailer", 1.06, 1.18),
]
MULT_BAD = [
    ("Quarterly earnings miss expectations", 0.82, 0.93),
    ("Regulators open a formal investigation", 0.80, 0.92),
    ("Fire at the main factory halts production", 0.85, 0.94),
    ("Credit rating downgraded", 0.86, 0.95),
]
GAMBLES = [  # (headline, chance of the good outcome, good move, bad move)
    ("Court rules this week on its core patent", 0.5, 10, -10),
    ("Phase 3 trial results for its new drug are due", 0.4, 14, -8),
    ("Bidding for a huge government contract", 0.3, 15, -5),
    ("Launching an untested product line", 0.6, 7, -9),
    ("Renegotiating its biggest supply contract", 0.5, 6, -6),
]
RUMOURS = [  # (headline, chance it is true, low, high) — the move only happens if true
    ("Rumour: a large group is in takeover talks", 0.4, 10, 16),
    ("Rumour: next-generation product hits a major setback", 0.5, -12, -6),
    ("Rumour: a strategic investment is about to close", 0.6, 4, 9),
    ("Rumour: auditors called in over accounting problems", 0.4, -14, -8),
]


def _clamp(v: float) -> float:
    return max(LO, min(HI, v))


def _fmt(x: float) -> str:
    return f"{x:+g}".replace("-", "−")


@dataclass
class NewsItem:
    id: int
    headline: str
    kind: str  # add | mult | gamble | rumour
    phase: int  # the phase it belongs to; its effect is announced when that phase ends
    lo: float = 0.0  # add / rumour: points range; mult: factor range
    hi: float = 0.0
    amount: float = 0.0  # add / rumour: the actual points
    factor: float = 1.0  # mult: the actual factor
    prob: float = 1.0  # gamble: chance of the good outcome; rumour: chance it is true
    good_move: float = 0.0  # gamble
    bad_move: float = 0.0  # gamble
    happened: bool = True  # gamble: the good outcome came up; rumour: it was true
    at: float = 0.0  # seconds into its phase when it pops up
    public: bool = False
    resolved: bool = False

    def apply(self, v: float) -> float:
        if self.kind == "mult":
            return _clamp(v * self.factor)
        if self.kind == "gamble":
            return _clamp(v + (self.good_move if self.happened else self.bad_move))
        if self.kind == "rumour" and not self.happened:
            return v
        return _clamp(v + self.amount)

    def apply_random(self, v: float, rng: random.Random) -> float:
        """Apply a fresh draw from what the announcement says (for pricing news not yet resolved)."""
        if self.kind == "mult":
            return _clamp(v * rng.uniform(self.lo, self.hi))
        if self.kind == "gamble":
            return _clamp(v + (self.good_move if rng.random() < self.prob else self.bad_move))
        if self.kind == "rumour" and rng.random() >= self.prob:
            return v
        return _clamp(v + rng.randint(int(self.lo), int(self.hi)))

    def estimate(self) -> str:
        """What is known when the item pops up."""
        if self.kind == "mult":
            return f"×{self.lo:.2f} to ×{self.hi:.2f}"
        if self.kind == "gamble":
            p = round(self.prob * 100)
            return f"{p}%: {_fmt(self.good_move)} · {100 - p}%: {_fmt(self.bad_move)}"
        if self.kind == "rumour":
            return f"{round(self.prob * 100)}% likely true · if true {_fmt(self.lo)} to {_fmt(self.hi)}"
        return f"{_fmt(self.lo)} to {_fmt(self.hi)}"

    def result(self) -> str:
        """The actual effect, announced when the phase ends."""
        if self.kind == "mult":
            return f"×{self.factor:.2f}"
        if self.kind == "gamble":
            return f"{'good' if self.happened else 'bad'} outcome: {_fmt(self.good_move if self.happened else self.bad_move)}"
        if self.kind == "rumour":
            return f"true: {_fmt(self.amount)}" if self.happened else "false: no effect"
        return _fmt(self.amount)

    def direction(self) -> int:
        if self.kind == "mult":
            return 1 if self.factor > 1 else -1 if self.factor < 1 else 0
        if self.kind == "gamble":
            return 1 if self.happened else -1
        if self.kind == "rumour" and not self.happened:
            return 0
        return 1 if self.amount > 0 else -1 if self.amount < 0 else 0

    def view(self) -> dict:
        d = {"id": self.id, "headline": self.headline, "kind": self.kind, "phase": self.phase,
             "estimate": self.estimate(), "resolved": self.resolved}
        if self.resolved:
            d.update(result=self.result(), dir=self.direction())
        return d


class _Deck:
    """Draws headlines without repeats within a round (falls back to repeats if a pool runs dry)."""

    FULL = {"add+": ADD_GOOD, "add-": ADD_BAD, "mult+": MULT_GOOD, "mult-": MULT_BAD,
            "gamble": GAMBLES, "rumour": RUMOURS}

    def __init__(self, rng: random.Random):
        self.rng = rng
        self.pools = {k: rng.sample(v, len(v)) for k, v in self.FULL.items()}

    def take(self, key: str):
        pool = self.pools[key]
        return pool.pop() if pool else self.rng.choice(self.FULL[key])


def random_item(rng: random.Random, i: int, phase: int, deck: _Deck | None = None) -> NewsItem:
    deck = deck or _Deck(rng)
    roll, acc, kind = rng.random(), 0.0, "add"
    for k, w in KIND_WEIGHTS:
        acc += w
        if roll < acc:
            kind = k
            break
    good = rng.random() < 0.5
    if kind == "add":
        h, lo, hi = deck.take("add+" if good else "add-")
        return NewsItem(i, h, "add", phase, lo=lo, hi=hi, amount=float(rng.randint(lo, hi)))
    if kind == "mult":
        h, lo, hi = deck.take("mult+" if good else "mult-")
        return NewsItem(i, h, "mult", phase, lo=lo, hi=hi, factor=round(rng.uniform(lo, hi), 2))
    if kind == "gamble":
        h, p, up, down = deck.take("gamble")
        return NewsItem(i, h, "gamble", phase, prob=p, good_move=float(up), bad_move=float(down),
                        happened=rng.random() < p)
    h, p, lo, hi = deck.take("rumour")
    return NewsItem(i, h, "rumour", phase, lo=lo, hi=hi, prob=p, amount=float(rng.randint(lo, hi)),
                    happened=rng.random() < p)


class EventMarket:
    kind = "events"

    def __init__(self, rng: random.Random, phases: int = 8, rate: str = "mid", phase_seconds: float = 45):
        self.rng = rng
        self.rate = rate if rate in RATES else "mid"
        self.phases = max(1, int(phases))
        lo_n, hi_n = RATES[self.rate]
        deck = _Deck(rng)
        self.batches: list[list[NewsItem]] = []
        v, i = BASE, 0
        for k in range(1, self.phases + 1):
            n = rng.randint(lo_n, hi_n)
            offsets = sorted(rng.uniform(0.12, 0.82) * phase_seconds for _ in range(n))
            batch = []
            for t in offsets:
                it = random_item(rng, i, k, deck)
                it.at = t
                v = it.apply(v)
                batch.append(it)
                i += 1
            self.batches.append(batch)
        self.final = round(v, 1)
        self.revealed = 0  # phases whose news has been resolved

    # ---- state ------------------------------------------------------------
    @property
    def value(self) -> float:
        """Settlement value: after every phase's news."""
        return self.final

    @property
    def items(self) -> list[NewsItem]:
        return [it for b in self.batches for it in b]

    def resolved_value(self) -> float:
        """The value after the effects announced so far. Never shown to players; bots use it."""
        v = BASE
        for it in self.items:
            if it.resolved:
                v = it.apply(v)
        return v

    # ---- clock-driven ----------------------------------------------------
    def due(self, phase: int, seconds_in: float) -> list[NewsItem]:
        """Items of the running phase whose moment has come."""
        if not 1 <= phase <= len(self.batches):
            return []
        out = [it for it in self.batches[phase - 1] if not it.public and it.at <= seconds_in]
        for it in out:
            it.public = True
        return out

    # ---- market interface -----------------------------------------------
    def describe(self) -> dict:
        lo_n, hi_n = RATES[self.rate]
        per = f"{lo_n}" if lo_n == hi_n else f"{lo_n}–{hi_n}"
        return {"kind": self.kind, "title": f"Final value of {COMPANY} stock (0–100)",
                "detail": f"Starts at {BASE:g}. Each phase brings {per} news item{'s' if hi_n > 1 else ''}, shown "
                          "with its expected effect when it breaks. The actual effects are announced when the phase "
                          "ends: a fixed move, a percentage, or a gamble with known odds; rumours only count if true. "
                          "Effects apply in order and the value stays between 0 and 100. Work the value out yourself.",
                "unit": "", "base": BASE, "phases": self.phases}

    def private_info(self, player_index: int) -> dict | None:
        return None

    def reveal_next(self) -> dict | None:
        """A phase ended: its remaining items come out and every item's actual effect is announced."""
        if self.revealed >= len(self.batches):
            return None
        batch = self.batches[self.revealed]
        self.revealed += 1
        late = [it.id for it in batch if not it.public]
        for it in batch:
            it.public = it.resolved = True
        return {"type": "news", "items": [it.view() for it in batch], "late": late} if batch else None

    def reveal_rest(self) -> dict | None:
        """Closing period: every remaining item comes out with its effect."""
        items, late = [], []
        while self.revealed < len(self.batches):
            r = self.reveal_next()
            if r:
                items += r["items"]
                late += r["late"]
        return {"type": "news", "items": items, "late": late} if items else None

    def public_state(self) -> dict:
        return {"news": [it.view() for it in self.items if it.public], "base": BASE}

    def final_state(self) -> dict:
        for it in self.items:
            it.public = it.resolved = True
        return {"value": self.final, "news": [it.view() for it in self.items], "base": BASE}


def simulate_final(m: EventMarket, rng: random.Random) -> float:
    """One possible final value for someone who knows what is public right now."""
    lo_n, hi_n = RATES[m.rate]
    deck = _Deck(rng)
    v = BASE
    for it in m.items:
        if it.resolved:
            v = it.apply(v)
        elif it.public:
            v = it.apply_random(v, rng)
    running = m.revealed + 1 if m.revealed < len(m.batches) else None  # the phase whose news is still coming
    if running is not None:
        shown = sum(1 for it in m.batches[running - 1] if it.public)
        n = rng.randint(max(lo_n, shown), max(hi_n, shown))
        for _ in range(n - shown):
            v = random_item(rng, 0, running, deck).apply(v)
        future = range(running + 1, m.phases + 1)
    else:
        future = range(0)
    for k in future:
        for _ in range(rng.randint(lo_n, hi_n)):
            v = random_item(rng, 0, k, deck).apply(v)
    return round(v, 1)
