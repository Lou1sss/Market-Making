"""Server-side trading bots.

Every bot holds a belief about the settlement value: a centre and a standard deviation,
which give it a 90% confidence interval. It quotes around that interval (wide when unsure,
tight when sure) and trades against prices that fall outside it.

Estimation questions: beliefs live in log space (errors are multiplicative). Each bot
starts from the true answer plus large independent noise, then narrows its interval
from (1) a fresh private noisy signal every phase, (2) the numeric bounds behind each
public hint, and (3) partly trusting the market mid when quoting.

Card / dice sums: beliefs are exact — mean and standard deviation of the sum given the
public cards and the bot's own private card — plus a little trust in the market mid,
which carries other players' private information.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass

Z90 = 1.645  # half-width of a 90% normal interval, in standard deviations


def _pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2 * math.pi) if math.isfinite(x) else 0.0


def _cdf(x: float) -> float:
    if x == math.inf:
        return 1.0
    if x == -math.inf:
        return 0.0
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


@dataclass(frozen=True)
class Level:
    init_sigma: float  # estimation questions: log-space noise of the opening guess
    signal_sigma: float  # log-space noise of each per-phase private signal
    market_sigma: float  # how noisy the bot thinks the market mid is (log space)
    max_market_weight: float
    quote_k: float  # quoted half-spread, in (effective) standard deviations
    sum_opinion: float  # card/dice bots: personal bias, in standard deviations, redrawn each phase
    herd: float  # how far recent one-sided order flow moves a bot's fair value, in (effective) std devs
    # behaviour (difficulty is about play, never about extra information)
    skew: float = 0.8  # how hard quotes lean against inventory
    pull_prob: float = 1.0  # chance a decision starts by pulling quotes the new information made stale
    react: float = 1.0  # multiplier on reaction delays (lower = quicker)
    sizes: tuple = (1, 1, 2, 2, 3)  # lots per order
    fast_reflex: bool = False  # after a reveal or news: re-think within about a second (pull, then snipe)
    adapt: bool = False  # widen quotes after being picked off (adverse selection)
    size_by_edge: bool = False  # take more lots when the mispricing is bigger
    arb: bool = False  # trade put-call parity gaps


LEVELS = {
    # Easy: a noisy opinion, wide quotes, slow, often forgets to pull stale quotes after news, barely
    # manages inventory and follows the crowd. Leaves money on the table for a learner to pick up.
    "easy": Level(init_sigma=math.log(4), signal_sigma=math.log(3.5), market_sigma=math.log(1.6),
                  max_market_weight=0.25, quote_k=0.6, sum_opinion=0.8, herd=1.8,
                  skew=0.15, pull_prob=0.3, react=1.5, sizes=(1, 1, 2)),
    # Normal: the original bot. ~2/3 of opening guesses land within x/÷3 of the truth; a few are off by 10x.
    # Tuned by simulation (6 bots, 4 phases): the mid starts ~1.4x off the answer and narrows each phase.
    "normal": Level(init_sigma=math.log(3), signal_sigma=math.log(2.5), market_sigma=math.log(1.6),
                    max_market_weight=0.35, quote_k=0.35, sum_opinion=0.3, herd=1.2),
    # Hard: the same information as Normal, better play. Tight quotes that widen after being picked off,
    # pulls stale quotes and snipes others' within about a second of news, sizes up with the edge,
    # manages inventory firmly, rarely follows the crowd, trades parity gaps.
    "hard": Level(init_sigma=math.log(3), signal_sigma=math.log(2.5), market_sigma=math.log(1.6),
                  max_market_weight=0.35, quote_k=0.25, sum_opinion=0.15, herd=0.4,
                  skew=1.2, react=0.7, sizes=(1, 2, 2, 3), fast_reflex=True, adapt=True,
                  size_by_edge=True, arb=True),
}
LEVEL_NAMES = ("easy", "normal", "hard")


class Pricing:
    """Monte Carlo pricing of any contract: sample outcomes from the bot's own belief, apply each
    contract's payoff, quote around the mean with a width set by the standard deviation."""

    N_SAMPLES = 200
    mid_weight = 0.25  # how much a bot leans on each contract's market mid
    widen: dict = {}  # contract id -> spread multiplier after being picked off (hard bots); set per brain

    def sample(self, rng: random.Random, k: int) -> list:  # pragma: no cover - implemented by subclasses
        raise NotImplementedError

    def estimate(self, contracts, rng: random.Random) -> dict:
        samples = self.sample(rng, self.N_SAMPLES)
        out = {}
        for c in contracts:
            xs = [c.payoff(o) for o in samples]
            m = sum(xs) / len(xs)
            out[c.id] = (m, math.sqrt(sum((x - m) ** 2 for x in xs) / len(xs)))
        return out

    def opinion_for(self, cid: str) -> float:
        if cid not in self.opinions:
            self.opinions[cid] = self.rng.gauss(0, self.level.sum_opinion)
        return self.opinions[cid]

    def contract_quote(self, c, est, mid, push, skew_frac, restless) -> tuple[float, float, float]:
        """(bid, ask, fair) in price units. skew_frac = position / position limit."""
        mean, sd = est
        sd = max(sd, c.tick)
        fair = mean + (self.opinion_for(c.id) + push) * sd
        if mid is not None:
            fair = (1 - self.mid_weight) * fair + self.mid_weight * mid
        if c.bounded:
            fair = min(100.0, max(0.0, fair))
        half = max(self.level.quote_k * sd * (1 - 0.4 * restless) * self.widen.get(c.id, 1.0), c.tick)
        shift = skew_frac * half * self.level.skew  # lean against inventory
        return fair - half - shift, fair + half - shift, fair


class FermiBrain(Pricing):
    """Belief about an estimation question's answer."""

    def __init__(self, market, rng: random.Random, level: Level):
        self.rng, self.level = rng, level
        self.opinions: dict[str, float] = {}
        self.truth = market.value
        self.log = market.value > 0
        self.scale = max(abs(market.value), 1.0)
        self.mu = self._to(self.truth) + rng.gauss(0, level.init_sigma)
        self.sigma = level.init_sigma
        self.bounds_applied = 0
        self.history = [self.ci()]

    # transformed space: log for positive answers, otherwise linear scaled by magnitude
    def _to(self, v: float) -> float:
        return math.log(v) if self.log else v / self.scale

    def from_space(self, x: float) -> float:
        return math.exp(min(x, 700)) if self.log else x * self.scale

    def ci(self) -> list[float]:
        f = self.from_space
        return [f(self.mu - Z90 * self.sigma), f(self.mu), f(self.mu + Z90 * self.sigma)]

    def on_phase(self, market) -> None:
        # (1) a new private signal, combined by precision
        x = self._to(self.truth) + self.rng.gauss(0, self.level.signal_sigma)
        t0, t1 = 1 / self.sigma ** 2, 1 / self.level.signal_sigma ** 2
        self.mu = (t0 * self.mu + t1 * x) / (t0 + t1)
        self.sigma = 1 / math.sqrt(t0 + t1)
        # (2) bounds behind newly revealed public hints
        for lo, hi in market.bounds[self.bounds_applied:market.revealed]:
            self.apply_bounds(lo, hi)
        self.bounds_applied = max(self.bounds_applied, market.revealed)
        self.opinions = {}
        self.history.append(self.ci())

    def sample(self, rng: random.Random, k: int) -> list:
        return [self.from_space(rng.gauss(self.mu, self.sigma)) for _ in range(k)]

    def contract_quote(self, c, est, mid, push, skew_frac, restless):
        if c.id != "main":
            return super().contract_quote(c, est, mid, push, skew_frac, restless)
        # the answer itself: quote in log space around the belief, partly trusting the market
        f, h = self.quote_params(mid, push)
        h *= (1 - 0.4 * restless) * self.widen.get(c.id, 1.0)
        shift = skew_frac * h * self.level.skew
        return self.from_space(f - h - shift), self.from_space(f + h - shift), self.from_space(f)

    def apply_bounds(self, lo: float | None, hi: float | None) -> None:
        def conv(v, default):
            if v is None or (self.log and v <= 0):
                return default
            return self._to(v)
        blo, bhi = conv(lo, -math.inf), conv(hi, math.inf)
        if math.isinf(blo) != math.isinf(bhi) and blo <= self.mu <= bhi:
            # A one-sided hint ("more than X") only corrects bots whose central guess breaks it.
            # Truncating everyone's tail would push all bots the same way and bias the market.
            return
        # Posterior = the normal belief truncated to [blo, bhi]; keep its exact mean and variance.
        a, b = (blo - self.mu) / self.sigma, (bhi - self.mu) / self.sigma
        mass = _cdf(b) - _cdf(a)
        if mass > 1e-9:
            pa, pb = _pdf(a), _pdf(b)
            ta = a * pa if math.isfinite(a) else 0.0
            tb = b * pb if math.isfinite(b) else 0.0
            shift = (pa - pb) / mass
            var = 1 + (ta - tb) / mass - shift ** 2
            self.mu += self.sigma * shift
            self.sigma = max(self.sigma * math.sqrt(max(var, 1e-6)), 1e-6)
        else:
            # The hint rules out the whole belief: the truncated mass sits just inside the violated bound.
            width = 2 * math.log(2) if self.log else self.sigma
            if b <= 0:
                lo_e, hi_e = max(blo, bhi - width), bhi
            else:
                lo_e, hi_e = blo, min(bhi, blo + width)
            self.mu = (lo_e + hi_e) / 2
            self.sigma = max((hi_e - lo_e) / (2 * Z90), 1e-6)

    def quote_params(self, mid: float | None, push: float = 0.0) -> tuple[float, float]:
        """(fair, half-width) in transformed space, after partly trusting the market and the flow.
        push: signed herd impulse in standard deviations (see flow_pressure)."""
        f, s = self.mu, self.sigma
        if mid is not None and (mid > 0 or not self.log):
            m = self._to(mid)
            w = min(self.level.max_market_weight, s ** 2 / (s ** 2 + self.level.market_sigma ** 2))
            f = (1 - w) * f + w * m
            s = s * (1 - 0.4 * w)
        return f + push * s, self.level.quote_k * s

    def rel_uncertainty(self) -> float:
        return self.sigma if self.log else self.sigma


class SumBrain(Pricing):
    """Belief about the cards / dice from the public cards plus the bot's own card."""

    def __init__(self, market, player_index: int, rng: random.Random, level: Level):
        self.market, self.level, self.rng = market, level, rng
        self.hint = market.private_info(player_index)
        self.opinion = rng.gauss(0, level.sum_opinion)  # keeps bots from all agreeing exactly
        self.opinions: dict[str, float] = {}
        self.history = [self.ci()]

    def sample(self, rng: random.Random, k: int) -> list:
        m = self.market
        known = set(m.revealed)
        if self.hint:
            known.add(self.hint["slot"])
        unknown = [i for i in range(m.count) if i not in known]
        if m.source == "cards":
            seen = {(m.items[i]["value"], m.items[i]["suit"]) for i in known}
            pool = [{"value": v, "suit": s} for v in range(1, 14) for s in range(4) if (v, s) not in seen]
        out = []
        for _ in range(k):
            items = list(m.items)
            draws = rng.sample(pool, len(unknown)) if m.source == "cards" else \
                [{"value": rng.randint(1, m.sides)} for _ in unknown]
            for i, d in zip(unknown, draws):
                items[i] = d
            out.append(items)
        return out

    def stats(self) -> tuple[float, float]:
        m = self.market
        known = set(m.revealed)
        if self.hint:
            known.add(self.hint["slot"])
        known_sum = sum(m.items[i]["value"] for i in known)
        n = m.count - len(known)
        if m.source == "cards":
            pool = [v for v in range(1, 14) for _ in range(4)]
            for i in known:
                pool.remove(m.items[i]["value"])
            N = len(pool)
            mean_p = sum(pool) / N
            var_p = sum((v - mean_p) ** 2 for v in pool) / N
            var = n * var_p * (N - n) / (N - 1) if N > 1 else 0.0
        else:
            mean_p = (m.sides + 1) / 2
            var = n * (m.sides ** 2 - 1) / 12
        return known_sum + n * mean_p, math.sqrt(var)

    def ci(self) -> list[float]:
        mean, sd = self.stats()
        return [mean - Z90 * sd, mean, mean + Z90 * sd]

    def from_space(self, x: float) -> float:
        return x

    def on_phase(self, market) -> None:
        self.opinion = self.rng.gauss(0, self.level.sum_opinion)
        self.opinions = {}
        self.history.append(self.ci())

    def quote_params(self, mid: float | None, push: float = 0.0) -> tuple[float, float]:
        mean, sd = self.stats()
        mean += (self.opinion + push) * sd
        if mid is not None:
            mean = 0.75 * mean + 0.25 * mid  # others' private cards show up in the mid
        return mean, self.level.quote_k * max(sd, 0.5)

    def rel_uncertainty(self) -> float:
        mean, sd = self.stats()
        return sd / max(abs(mean), 1.0)


# Timing, by the room's "bot speed" setting (seconds, before each bot's personal pace factor):
#   think: gap between unprompted decisions. Kept long on purpose: most activity is a reaction to
#          trades and phase changes, so the market is quiet, then moves in bursts (tuned by simulation).
#   step:  gap between the individual clicks that carry a decision out.
#   react: multiplier on reaction delays to trades and new phases.
SPEEDS = {
    "slow": {"think": (16.0, 30.0), "step": (1.0, 2.5), "react": 1.6},
    "normal": {"think": (10.0, 20.0), "step": (0.6, 1.6), "react": 1.0},
    "fast": {"think": (5.0, 10.0), "step": (0.3, 0.8), "react": 0.6},
}
PACE_RANGE = (0.7, 1.4)  # each bot is consistently a bit quicker or slower than the others
HERD_RANGE = (0.1, 1.3)  # each bot's appetite for following the flow: near 0 = ignores it
FLOW_HALF_LIFE = 6.0  # seconds; how quickly old trades stop mattering
FLOW_SCALE = 4.0  # lots of net aggressive volume that count as "strong" pressure


# A quiet market makes bots restless. After QUIET_AFTER seconds without a trade they tighten
# their quotes and start probing with small trades in the direction their own view points.
QUIET_AFTER = 4.0
QUIET_RAMP = 15.0  # seconds of further quiet until restlessness is at its maximum


def restlessness(quiet_s: float) -> float:
    """0 while trades are flowing, rising to 1 after a long quiet spell."""
    return max(0.0, min(1.0, (quiet_s - QUIET_AFTER) / QUIET_RAMP))


def reaction_delay(rng: random.Random, pace: float) -> float:
    """Time to react to a new round / phase: a quick few go first, the rest trickle in."""
    return min(15.0, 0.8 + rng.expovariate(1 / 2.5)) * pace


def event_delay(rng: random.Random, pace: float) -> float:
    """Time to react to a trade: the quickest bots in well under a second, others over the next few."""
    return min(8.0, 0.25 + rng.expovariate(1 / 1.6)) * pace


def flow_pressure(trades: list[dict], now_ms: int) -> float:
    """Recent net aggressive volume (buys +, sells -), decayed by age, squashed to (-1, 1)."""
    total = 0.0
    for t in reversed(trades):
        age = (now_ms - t["ts"]) / 1000
        if age > FLOW_HALF_LIFE * 4:
            break
        total += (1 if t["aggr"] == "buy" else -1) * t["qty"] * 0.5 ** (age / FLOW_HALF_LIFE)
    return math.tanh(total / FLOW_SCALE)


class EventBrain(Pricing):
    """Belief about the news-driven stock. The bot applies the effects announced so far, draws the news
    that is out but not yet resolved from its announced range or odds, and simulates the news still to
    come (same mix of fixed, percentage, gamble and rumour effects) to price the final value."""

    N_PATHS = 600
    mid_weight = 0.15  # the news is the main driver; lean on the crowd only lightly

    def __init__(self, market, player_id: str, rng: random.Random, level: Level):
        self.market, self.pid, self.level, self.rng = market, player_id, level, rng
        self.opinion = rng.gauss(0, level.sum_opinion)
        self.opinions: dict[str, float] = {}
        self._key = None
        self._paths: list[float] = []
        self.history = [self.ci()]

    def paths(self) -> list[float]:
        from .events import simulate_final
        m = self.market
        key = (m.revealed, sum(1 for it in m.items if it.public))
        if self._key != key:
            r = random.Random(self.rng.random())
            self._paths = sorted(simulate_final(m, r) for _ in range(self.N_PATHS))
            self._key = key
        return self._paths

    def sample(self, rng: random.Random, k: int) -> list:
        xs = self.paths()
        return [xs[rng.randrange(len(xs))] for _ in range(k)]

    def stats(self) -> tuple[float, float]:
        xs = self.paths()
        mean = sum(xs) / len(xs)
        return mean, math.sqrt(sum((x - mean) ** 2 for x in xs) / len(xs))

    def ci(self) -> list[float]:
        xs = self.paths()
        mean, _ = self.stats()
        return [xs[int(len(xs) * 0.05)], mean, xs[min(len(xs) - 1, int(len(xs) * 0.95))]]

    def from_space(self, x: float) -> float:
        return x

    def on_phase(self, market) -> None:
        self.opinion = self.rng.gauss(0, self.level.sum_opinion)
        self.opinions = {}
        self.history.append(self.ci())

    def quote_params(self, mid: float | None, push: float = 0.0) -> tuple[float, float]:
        mean, sd = self.stats()
        mean += (self.opinion + push) * sd
        if mid is not None:
            mean = (1 - self.mid_weight) * mean + self.mid_weight * mid
        return mean, self.level.quote_k * max(sd, 1.0)

    def rel_uncertainty(self) -> float:
        mean, sd = self.stats()
        return sd / 50


def make_brain(market, player_index: int, rng: random.Random, level_name: str = "normal", player_id: str = ""):
    level = LEVELS.get(level_name, LEVELS["normal"])
    if market.kind == "fermi":
        brain = FermiBrain(market, rng, level)
    elif market.kind == "events":
        brain = EventBrain(market, player_id, rng, level)
    else:
        brain = SumBrain(market, player_index, rng, level)
    brain.widen = {}
    brain.level_name = level_name if level_name in LEVELS else "normal"
    return brain
