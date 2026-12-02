"""Sub-markets ("contracts") that all settle on the same draw of the underlying.

Every round has a main contract (the sum, the answer, the value) plus up to five extra
contracts chosen by the host: statistics of the cards / dice, and options on the main value.

Normalisation: each contract has a multiplier = 10 / (prior standard deviation of its
settlement value), so one lot carries about 10 points of risk in every market.
P&L in points = multiplier * (settlement - trade price) * lots.
"""
from __future__ import annotations

import math
import random
import statistics
from dataclasses import dataclass, field
from typing import Callable

RISK_PER_LOT = 10.0
MAX_EXTRA = 5  # main + 5 = 6 ladders at most
NICE = [0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000,
        20000, 50000, 100000, 200000, 500000, 1000000]


def nice_tick(sd: float) -> float:
    """A round price increment near sd/20 (nearest on a log scale)."""
    target = max(sd / 20, 0.01)
    return min(NICE, key=lambda t: abs(math.log(t / target)))


def fmt_num(x: float) -> str:
    return f"{x:g}" if abs(x) < 1e6 else f"{x:,.0f}"


# ---------------------------------------------------------------- statistics of cards / dice
# Each takes the list of items ({"value", "suit"}) in slot order and the dice face count.
def _v(items):
    return [it["value"] for it in items]


DICE_STATS = {
    # key: (label, function, availability(n), description)
    "product": ("Product", lambda it, s: math.prod(_v(it)), lambda n: n <= 5, "All dice multiplied. Heavily skewed: now and then it is huge"),
    "product3": ("Product of first 3", lambda it, s: math.prod(_v(it)[:3]), lambda n: n > 5, "Dice 1–3 multiplied"),
    "spread": ("Range", lambda it, s: max(_v(it)) - min(_v(it)), lambda n: True, "Highest minus lowest"),
    "odd": ("Odd count", lambda it, s: sum(v % 2 for v in _v(it)), lambda n: True, "How many dice show an odd number"),
    "top": ("Top-face count", lambda it, s: _v(it).count(s), lambda n: True, "How many dice show the top face (a 6 on a d6)"),
    "max": ("Highest", lambda it, s: max(_v(it)), lambda n: n <= 4, "The highest die"),
    "min": ("Lowest", lambda it, s: min(_v(it)), lambda n: n <= 4, "The lowest die"),
}
CARD_STATS = {
    "hearts": ("Hearts sum", lambda it, s: sum(i["value"] for i in it if i["suit"] == 1), lambda n: True, "Sum of the hearts only"),
    "red": ("Red cards", lambda it, s: sum(1 for i in it if i["suit"] in (1, 2)), lambda n: True, "How many hearts and diamonds"),
    "face": ("Face cards", lambda it, s: sum(1 for i in it if i["value"] >= 11), lambda n: True, "How many J, Q and K"),
    "spread": ("Range", lambda it, s: max(_v(it)) - min(_v(it)), lambda n: True, "Highest card minus lowest"),
    "max": ("High card", lambda it, s: max(_v(it)), lambda n: n <= 6, "The highest card"),
    "min": ("Low card", lambda it, s: min(_v(it)), lambda n: n <= 6, "The lowest card"),
    "pairs": ("Pairs", lambda it, s: sum(1 for a in range(len(it)) for b in range(a + 1, len(it))
                                     if it[a]["value"] == it[b]["value"]), lambda n: n >= 5, "Number of same-rank pairs (three of a kind counts as 3)"),
}
OPTION_KEYS = ["call", "put", "straddle", "binary", "band"]
OPTION_LABELS = {"call": "Call", "put": "Put", "straddle": "Straddle", "binary": "Binary", "band": "Range binary"}
UNAVAILABLE_WHY = {
    "product": "Too large above 5 dice: use Product of first 3",
    "product3": "With 5 dice or fewer, use Product",
    "max": "With many items it is almost always the top value",
    "min": "With many items it is almost always the bottom value",
    "pairs": "With few cards it is almost always 0",
}

PRESETS = {
    "cards": [("Starter", ["binary"]), ("Direction", ["call", "put"]), ("Volatility", ["straddle", "band"]),
              ("Arbitrage", ["call", "put", "binary"]), ("Exotic", ["hearts", "pairs", "binary"])],
    "dice": [("Starter", ["binary"]), ("Direction", ["call", "put"]), ("Volatility", ["straddle", "band"]),
             ("Arbitrage", ["call", "put", "binary"]), ("Exotic", ["top", "product", "binary"])],
    "events": [("Starter", ["binary"]), ("Direction", ["call", "put"]), ("Volatility", ["straddle", "band"]),
               ("Arbitrage", ["call", "put", "binary"])],
    "fermi": [("Starter", ["binary"]), ("Volatility", ["straddle", "band"]), ("All", ["binary", "straddle", "band"])],
}
DEFAULT_EXTRA = {"cards": [], "dice": [], "events": [], "fermi": []}  # the host opts in


def catalog(market: str, n: int) -> list[dict]:
    """What the lobby can offer for this underlying and item count."""
    out = []
    stats = DICE_STATS if market == "dice" else CARD_STATS if market == "cards" else {}
    for key, (label, _, ok, desc) in stats.items():
        out.append({"key": key, "label": label, "group": "stats", "ok": ok(n), "desc": desc,
                    "why": "" if ok(n) else UNAVAILABLE_WHY.get(key, "")})
    for key in OPTION_KEYS:
        ok = not (market == "fermi" and key in ("call", "put"))
        out.append({"key": key, "label": OPTION_LABELS[key], "group": "options", "ok": ok, "desc": "",
                    "why": "" if ok else "Estimates span orders of magnitude, so no calls or puts"})
    return out


def valid_extra(market: str, n: int, keys) -> list[str]:
    allowed = {c["key"] for c in catalog(market, n) if c["ok"]}
    out = []
    for k in keys if isinstance(keys, list) else []:
        if isinstance(k, str) and k in allowed and k not in out:
            out.append(k)
    return out[:MAX_EXTRA]


# ---------------------------------------------------------------- contracts
@dataclass
class Contract:
    id: str
    name: str
    kind: str  # main | stat | option
    payoff: Callable  # outcome -> settlement value
    desc: str = ""
    mean: float = 0.0
    sd: float = 1.0
    mult: float | None = 1.0  # None until known (estimation question before phase 2)
    tick: float = 1.0
    listed: bool = True
    tail: bool = False
    bounded: bool = False  # pays 0..100
    spec: dict = field(default_factory=dict)  # payoff shape for the post-round chart: type, k, lo, hi

    def view(self) -> dict:
        return {"id": self.id, "name": self.name, "kind": self.kind, "desc": self.desc,
                "mean": round(self.mean, 4), "sd": round(self.sd, 4),
                "mult": None if self.mult is None else float(f"{self.mult:.6g}"), "tick": self.tick,
                "listed": self.listed, "tail": self.tail, "bounded": self.bounded, "spec": self.spec}


def _options(main_fn: Callable, mean: float, sd: float, integer: bool, keys: list[str]) -> list[Contract]:
    """Options on the main value, struck around its prior mean."""
    k = round(mean * 2) / 2
    kb = math.floor(mean) + 0.5 if integer else k
    lo, hi = (math.floor(mean - sd) + 0.5, math.floor(mean + sd) + 0.5) if integer else (mean - sd, mean + sd)
    defs = {
        "call": (f"Call {fmt_num(k)}", lambda o: max(main_fn(o) - k, 0.0), f"Pays max(main − {fmt_num(k)}, 0)", False),
        "put": (f"Put {fmt_num(k)}", lambda o: max(k - main_fn(o), 0.0), f"Pays max({fmt_num(k)} − main, 0)", False),
        "straddle": (f"Straddle {fmt_num(k)}", lambda o: abs(main_fn(o) - k), f"Pays |main − {fmt_num(k)}|: a bet on how far it moves", False),
        "binary": (f"Binary >{fmt_num(kb)}", lambda o: 100.0 if main_fn(o) > kb else 0.0,
                   f"Pays 100 if main > {fmt_num(kb)}, else 0. Price ≈ probability", True),
        "band": (f"Range {fmt_num(lo)}–{fmt_num(hi)}", lambda o: 100.0 if lo < main_fn(o) < hi else 0.0,
                 f"Pays 100 if main lands between {fmt_num(lo)} and {fmt_num(hi)}, else 0", True),
    }
    specs = {"call": {"type": "call", "k": k}, "put": {"type": "put", "k": k}, "straddle": {"type": "straddle", "k": k},
             "binary": {"type": "binary", "k": kb}, "band": {"type": "band", "lo": lo, "hi": hi}}
    return [Contract(key, defs[key][0], "option", defs[key][1], defs[key][2], bounded=defs[key][3], spec=specs[key])
            for key in OPTION_KEYS if key in keys]


def _calibrate(contracts: list[Contract], samples: list) -> None:
    for c in contracts:
        xs = [c.payoff(o) for o in samples]
        c.mean = statistics.fmean(xs)
        c.sd = max(statistics.pstdev(xs), 1e-6)
        c.mult = RISK_PER_LOT / c.sd
        c.tick = 1 if c.bounded else nice_tick(c.sd)
        # heavy right tail: the 99.9th percentile is many standard deviations out
        xs.sort()
        c.tail = (xs[int(len(xs) * 0.999)] - c.mean) / c.sd > 6


def build(market, settings, rng: random.Random) -> list[Contract]:
    """Contracts for a new round. Prior statistics come only from public information."""
    kind = market.kind if market.kind != "random" else market.source
    extra = valid_extra(kind, settings.count, settings.contracts)
    prng = random.Random(rng.random())
    if kind in ("cards", "dice"):
        n, sides = market.count, market.sides
        if kind == "dice":
            draw = lambda: [{"value": prng.randint(1, sides)} for _ in range(n)]
            stats, main_label = DICE_STATS, "Sum"
        else:
            deck = [{"value": v, "suit": s} for v in range(1, 14) for s in range(4)]
            draw = lambda: prng.sample(deck, n)
            stats, main_label = CARD_STATS, "Sum"
        main_fn = lambda items: float(sum(i["value"] for i in items))
        samples = [draw() for _ in range(6000)]
        main = Contract("main", main_label, "main", main_fn, "Main market", spec={"type": "main"})
        _calibrate([main], samples)
        out = [main] + [Contract(k, stats[k][0], "stat", (lambda f: lambda it: float(f(it, sides)))(stats[k][1]),
                                 stats[k][3], spec={"type": "stat"}) for k in extra if k in stats]
        out += _options(main_fn, main.mean, main.sd, True, extra)
        _calibrate(out[1:], samples)
        return out
    if kind == "events":
        from .events import EventMarket  # local import: events imports nothing from here
        vals = [float(EventMarket(prng, settings.phases, settings.event_rate).value) for _ in range(1500)]
        ident = lambda v: float(v)
        main = Contract("main", "Final value", "main", ident, "Main market", spec={"type": "main"})
        _calibrate([main], vals)
        main.tick = 1
        out = [main] + _options(ident, 50.0, main.sd, True, extra)
        _calibrate(out[1:], vals)
        return out
    # estimation question: only the main contract until the reference price X is known
    main = Contract("main", "Answer", "main", lambda v: float(v), "Main market", mult=None, tick=settings.tick,
                    spec={"type": "main"})
    pending = [Contract(k, OPTION_LABELS[k], "option", lambda v: 0.0, "Lists in phase 2, struck at the main market mid at the end of phase 1",
                        listed=False, bounded=k in ("binary", "band")) for k in extra]
    return [main] + pending


def list_fermi_options(contracts: list[Contract], x: float, rng: random.Random) -> None:
    """Estimation question, end of phase 1: fix the reference price X, the main multiplier and list options.
    Options assume the answer is roughly lognormal around X (x/÷3 at one standard deviation)."""
    main = contracts[0]
    main.mult = RISK_PER_LOT / x
    keys = [c.id for c in contracts[1:]]
    ident = lambda v: float(v)
    fresh = []
    for c in _options(ident, x, 0, False, keys):
        if c.id == "binary":
            c.name, c.desc = f"Binary >{fmt_num(x)}", f"Pays 100 if the answer > {fmt_num(x)}, else 0"
            c.payoff = lambda v, x=x: 100.0 if v > x else 0.0
            c.spec = {"type": "binary", "k": x}
        elif c.id == "band":
            lo, hi = x / 2, x * 2
            c.name, c.desc = f"Range {fmt_num(lo)}–{fmt_num(hi)}", f"Pays 100 if the answer is between {fmt_num(lo)} and {fmt_num(hi)}"
            c.payoff = lambda v, lo=lo, hi=hi: 100.0 if lo < v < hi else 0.0
            c.spec = {"type": "band", "lo": lo, "hi": hi}
        elif c.id == "straddle":
            c.name, c.desc = f"Straddle {fmt_num(x)}", f"Pays |answer − {fmt_num(x)}|"
            c.payoff = lambda v, x=x: abs(v - x)
            c.spec = {"type": "straddle", "k": x}
        fresh.append(c)
    prng = random.Random(rng.random())
    samples = [x * math.exp(prng.gauss(0, math.log(3))) for _ in range(6000)]
    _calibrate(fresh, samples)
    by_id = {c.id: c for c in fresh}
    for i, c in enumerate(contracts[1:], 1):
        if c.id in by_id:
            contracts[i] = by_id[c.id]
