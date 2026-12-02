"""Game room: players, settings, phases, trading rules and settlement.

Every round has several contracts (sub-markets) settling on the same draw of the underlying,
each with its own order book. P&L is normalised into points with per-contract multipliers
(see contracts.py), so every market carries about the same risk per lot.

Everything here is synchronous and runs on the asyncio event loop thread, so a room
processes one action at a time and needs no locks. Networking lives in app.py; the
room only queues outgoing events in `self.events`.
"""
from __future__ import annotations

import itertools
import math
import random
import secrets
import time
from dataclasses import asdict, dataclass, field

from . import contracts as ct
from .botbrain import (HERD_RANGE, LEVEL_NAMES, LEVELS, PACE_RANGE, SPEEDS, event_delay, flow_pressure, make_brain,
                       reaction_delay, restlessness)
from .engine import BUY, SELL, OrderBook, SubmitResult
from .events import RATES, EventMarket
from .markets import FermiMarket, RandomSumMarket
from .questions import CATEGORIES, HINTS_PER_QUESTION

TICKS = [0.01, 0.05, 0.1, 0.25, 0.5, 1, 5, 10, 50, 100, 1000]
MAX_OPEN_ORDERS = 40  # across all markets
MAX_PRICE = 1e12
HARD_MAX_PLAYERS = 200
MAX_BOTS = 10
BOT_NAMES = ["Alpha", "Bravo", "Charlie", "Delta", "Echo", "Foxtrot", "Golf", "Hotel", "India", "Juliet"]
BOOK_DEPTH = 300  # price levels per side sent to clients (the ladder shows every one)
ITEM_RANGE = (3, 8)  # cards / dice: one revealed per phase, so phases = count
EVENT_PHASES = 8  # default phases for the news-driven stock
MARKOUT_SECONDS = 10.0  # passive fills are judged by where the mid is this long afterwards
FAIR_SAMPLES = 400  # Monte Carlo draws for the post-round 'fair at the time' figure
MAX_ARBS = 5


class GameError(Exception):
    """A rule violation that is reported back to the player who caused it."""


def _clamp_int(v, lo, hi, default):
    try:
        v = int(v)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(lo, min(hi, v))


def _update_avg(p: "Player", cid: str, signed_qty: int, price: int) -> None:
    """Average entry price of the open position. Adding to it re-weights the average; reducing it
    keeps the average; crossing through zero starts again at the fill price. Call before pos changes."""
    q = p.pos.get(cid, 0)
    new = q + signed_qty
    if new == 0:
        p.avg.pop(cid, None)
    elif q == 0 or (q > 0) != (new > 0):
        p.avg[cid] = float(price)
    elif abs(new) > abs(q):
        p.avg[cid] = (p.avg.get(cid, price) * abs(q) + price * abs(signed_qty)) / abs(new)


@dataclass
class Settings:
    market: str = "cards"  # cards | dice | fermi | events
    count: int = 5  # number of cards / dice (= number of phases)
    sides: int = 6
    private_hints: bool = False
    contracts: list = field(default_factory=list)  # extra sub-markets (none by default)
    fermi_mode: str = "bank"  # bank | custom
    fermi_category: str = "all"
    custom_question: str = ""
    custom_answer: str = ""
    custom_unit: str = ""
    custom_hints: str = ""
    phases: int = 5
    phase_seconds: int = 45
    closing_seconds: int = 20  # after the last phase: no new information, time to digest it
    tutorial: bool = False  # guided practice room (coach marks on the client)
    tick: float = 1  # estimation question's main market only; other ticks are derived
    max_position: int = 20  # per market
    max_order_qty: int = 10
    cancel_on_reveal: bool = False
    show_counterparties: bool = False
    bot_speed: str = "normal"  # slow | normal | fast
    event_rate: str = "mid"  # events market: low | mid | high
    max_players: int = 50

    def hint_lines(self) -> list[str]:
        return [h.strip() for h in self.custom_hints.splitlines() if h.strip()][:9]

    @classmethod
    def from_dict(cls, d: dict, base: "Settings | None" = None) -> "Settings":
        s = Settings(**asdict(base)) if base else Settings()
        if not isinstance(d, dict):
            return s
        old_market = s.market
        if d.get("market") in ("cards", "dice", "fermi", "events"):
            s.market = d["market"]
        s.count = _clamp_int(d.get("count", s.count), *ITEM_RANGE, s.count)
        s.sides = _clamp_int(d.get("sides", s.sides), 2, 20, s.sides)
        s.phases = _clamp_int(d.get("phases", s.phases), 1, 10, s.phases)
        if s.market in ("cards", "dice"):
            s.count = max(ITEM_RANGE[0], min(ITEM_RANGE[1], s.count))
            s.phases = s.count
        if s.market == "events" and old_market != "events" and "phases" not in d:
            s.phases = EVENT_PHASES  # the news market reads best over a longer round
        s.phase_seconds = _clamp_int(d.get("phase_seconds", s.phase_seconds), 10, 900, s.phase_seconds)
        s.closing_seconds = _clamp_int(d.get("closing_seconds", s.closing_seconds), 0, 300, s.closing_seconds)
        s.max_position = _clamp_int(d.get("max_position", s.max_position), 1, 10000, s.max_position)
        s.max_order_qty = _clamp_int(d.get("max_order_qty", s.max_order_qty), 1, 1000, s.max_order_qty)
        s.max_players = _clamp_int(d.get("max_players", s.max_players), 2, HARD_MAX_PLAYERS, s.max_players)
        for b in ("private_hints", "cancel_on_reveal", "show_counterparties", "tutorial"):
            if b in d:
                setattr(s, b, bool(d[b]))
        try:
            t = float(d.get("tick", s.tick))
            if t in TICKS:
                s.tick = int(t) if t >= 1 else t
        except (TypeError, ValueError):
            pass
        if isinstance(d.get("event_rate"), str) and d["event_rate"] in RATES:
            s.event_rate = d["event_rate"]
        if isinstance(d.get("bot_speed"), str) and d["bot_speed"] in SPEEDS:
            s.bot_speed = d["bot_speed"]
        if d.get("fermi_mode") in ("bank", "custom"):
            s.fermi_mode = d["fermi_mode"]
        if d.get("fermi_category") in ["all", *CATEGORIES]:
            s.fermi_category = d["fermi_category"]
        for k, limit in (("custom_question", 300), ("custom_answer", 30), ("custom_unit", 20), ("custom_hints", 1000)):
            if k in d:
                setattr(s, k, str(d[k] or "")[:limit])
        if s.market == "fermi":  # a blind first phase, then one phase per hint
            s.phases = min(10, 1 + (len(s.hint_lines()) if s.fermi_mode == "custom" else HINTS_PER_QUESTION))
            s.phases = max(2, s.phases)  # sub-markets list at phase 2
        if "contracts" in d:
            s.contracts = ct.valid_extra(s.market, s.count, d["contracts"])
        elif s.market != old_market:
            s.contracts = list(ct.DEFAULT_EXTRA[s.market])
        s.contracts = ct.valid_extra(s.market, s.count, s.contracts)
        return s


@dataclass
class Player:
    id: str
    name: str
    token: str
    index: int  # join order; used to hand out private info
    connected: bool = False
    last_seen: float = field(default_factory=time.time)
    role: str = "player"  # player | moderator
    bot: bool = False
    bot_level: str = "normal"  # easy | normal | hard (bots only)
    pos: dict = field(default_factory=dict)  # contract id -> lots
    cash: dict = field(default_factory=dict)  # contract id -> cash in that contract's ticks
    avg: dict = field(default_factory=dict)  # contract id -> average entry price of the open position (ticks)
    volume: int = 0
    trade_count: int = 0
    fills: list = field(default_factory=list)
    total_pnl: float = 0.0  # points, across rounds
    rounds: int = 0
    wins: int = 0

    @property
    def position(self) -> int:  # main market
        return self.pos.get("main", 0)


class Room:
    def __init__(self, code: str, settings: Settings | None = None, seed: int | None = None):
        self.code = code
        self.settings = settings or Settings()
        self.rng = random.Random(seed)
        self.players: dict[str, Player] = {}
        self.host_id: str | None = None
        self.status = "lobby"  # lobby | running | settled
        self.round = 0
        self.phase = 0
        self.phase_ends_at = 0.0
        self.market: RandomSumMarket | FermiMarket | EventMarket | None = None
        self.closing = False  # the closing period after the last phase
        self.paused_left: float | None = None  # tutorial rooms only: seconds left in the phase while frozen
        self._paused_at = 0.0
        # post-round review, recorded during the round and shown only after settlement
        self.info_version = 0  # bumps whenever public information changes
        self._fair_cache: dict = {}
        self._fair_rng = random.Random(seed)
        self.round_fills: dict[str, list] = {}  # player id -> every fill this round, with fair value at the time
        self._markouts: list[dict] = []  # passive fills waiting for their markout
        self.arbs: list[dict] = []  # put-call parity gaps seen this round
        self._arb_checked = 0.0
        self.contracts: list[ct.Contract] = []
        self._oids = itertools.count(1)
        self.books: dict[str, OrderBook] = {}
        self.last_px: dict[str, float] = {}
        self.vol: dict[str, int] = {}
        self.values: dict[str, float] = {}  # settlement value per contract
        self.trades: list[dict] = []
        self.results: list[dict] = []
        self.used_questions: set[int] = set()
        self.brains: dict = {}  # bot player id -> belief model for the current round
        self.bot_next: dict[str, float] = {}  # bot id -> when it next thinks
        self.bot_plans: dict[str, list] = {}  # bot id -> remaining steps of its current plan
        self.bot_step_at: dict[str, float] = {}  # bot id -> when it takes the next step
        self.bot_pace: dict[str, float] = {}  # bot id -> personal speed factor
        self.bot_herd: dict[str, float] = {}  # bot id -> personal trend-following appetite
        self.bot_last_think: dict[str, float] = {}
        self.last_trade_at = 0.0
        self.bot_review: list[dict] = []
        self.events: list[tuple[str | None, dict]] = []  # (player_id or None for everyone, message)
        self.dirty = True
        self.created = time.time()
        self.last_activity = time.time()
        self._next_index = 0

    # ------------------------------------------------------------------ contracts
    def contract(self, cid) -> ct.Contract:
        for c in self.contracts:
            if c.id == cid:
                return c
        raise GameError("No such market")

    def _listed(self, cid) -> ct.Contract:
        c = self.contract(cid or "main")
        if not c.listed:
            raise GameError(f"{c.name} is not listed yet (it opens in phase 2)")
        return c

    @property
    def book(self) -> OrderBook:  # main market
        return self.books["main"]

    # ------------------------------------------------------------------ players
    def add_player(self, name: str) -> Player:
        name = " ".join(str(name or "").split())[:20] or "Player"
        if len(self.players) >= self.settings.max_players:
            raise GameError(f"The room is full ({self.settings.max_players} players max)")
        taken = {p.name for p in self.players.values()}
        base, n = name, 2
        while name in taken:
            name, n = f"{base}{n}", n + 1
        p = Player(id=secrets.token_hex(4), name=name, token=secrets.token_urlsafe(16), index=self._next_index)
        self._next_index += 1
        self.players[p.id] = p
        if self.host_id is None:
            self.host_id = p.id
        self.dirty = True
        return p

    def add_bot(self, actor: Player, level: str = "normal") -> None:
        self._require_host(actor)
        if level == "mixed":
            level = self.rng.choice(LEVEL_NAMES)
        if level not in LEVEL_NAMES:
            raise GameError("Unknown bot level")
        if self.status == "running":
            raise GameError("Bots cannot be added during a round")
        if self._custom_question():
            raise GameError("Bots cannot play a custom question")
        bots = [p for p in self.players.values() if p.bot]
        if len(bots) >= MAX_BOTS:
            raise GameError(f"At most {MAX_BOTS} bots per room")
        used = {p.name for p in bots}
        name = next((f"Bot·{n}" for n in BOT_NAMES if f"Bot·{n}" not in used), f"Bot·{len(bots) + 1}")
        p = self.add_player(name)
        p.bot = True
        p.bot_level = level
        p.connected = True
        self.bot_pace[p.id] = self.rng.uniform(*PACE_RANGE)
        self.bot_herd[p.id] = self.rng.uniform(*HERD_RANGE)
        p.token = ""  # nobody can log in as a bot

    def player_by_token(self, token: str) -> Player | None:
        for p in self.players.values():
            if p.token and secrets.compare_digest(p.token, str(token or "")):
                return p
        return None

    def set_connected(self, p: Player, connected: bool) -> None:
        p.connected = connected
        p.last_seen = time.time()
        self.dirty = True

    def remove_player(self, actor: Player, target_id: str) -> None:
        self._require_host(actor)
        if self.status == "running":
            raise GameError("Players cannot be removed during a round")
        target = self.players.get(target_id)
        if target is None or target.id == actor.id:
            return
        del self.players[target_id]
        self.events.append((target_id, {"t": "kicked"}))
        self.dirty = True

    def housekeeping(self, now: float) -> None:
        """Transfer host away from a long-gone host; drop long-gone players from the lobby."""
        host = self.players.get(self.host_id or "")
        if host is None or (not host.connected and now - host.last_seen > 20):
            candidates = [p for p in self.players.values() if p.connected and not p.bot]
            if candidates:
                new = min(candidates, key=lambda p: p.index)
                if new.id != self.host_id:
                    self.host_id = new.id
                    self._broadcast_info(f"{new.name} is now the host")
                    self.dirty = True
        if self.status == "lobby":
            gone = [p.id for p in self.players.values() if not p.connected and now - p.last_seen > 120]
            for pid in gone:
                del self.players[pid]
                self.dirty = True

    @property
    def connected_count(self) -> int:
        return sum(1 for p in self.players.values() if p.connected and not p.bot)

    # ------------------------------------------------------------------ lifecycle
    def update_settings(self, actor: Player, data: dict) -> None:
        self._require_host(actor)
        if self.status == "running":
            raise GameError("Settings cannot change during a round")
        self.settings = Settings.from_dict(data, self.settings)
        self.dirty = True

    def start(self, actor: Player) -> None:
        self._require_host(actor)
        if self.status == "running":
            raise GameError("The round has already started")
        s = self.settings
        if s.market == "fermi":
            if s.fermi_mode == "custom":
                if not s.custom_question.strip():
                    raise GameError("Write the custom question first")
                try:
                    answer = float(s.custom_answer)
                    if not math.isfinite(answer):
                        raise ValueError
                except ValueError:
                    raise GameError("The custom answer must be a number")
                hints = s.hint_lines()
                self.market = FermiMarket(s.custom_question.strip(), answer, s.custom_unit.strip(), hints, "Custom")
            else:
                self.market, idx = FermiMarket.from_bank(self.rng, s.fermi_category, self.used_questions)
                self.used_questions.add(idx)
        elif s.market == "events":
            self.market = EventMarket(self.rng, s.phases, s.event_rate, s.phase_seconds)
        else:
            self.market = RandomSumMarket(s.market, s.count, s.sides, 1, s.private_hints, self.rng)

        self.contracts = ct.build(self.market, s, self.rng)
        self._oids = itertools.count(1)
        self.books = {c.id: OrderBook(self._oids) for c in self.contracts}
        self.last_px, self.vol, self.values = {}, {}, {}
        self.trades = []
        self.results = []
        self.info_version += 1
        self._fair_cache = {}
        self.round_fills, self._markouts, self.arbs = {}, [], []
        for p in self.players.values():
            p.pos, p.cash, p.avg = {}, {}, {}
            p.volume = p.trade_count = 0
            p.fills = []
            p.role = "player"
        if self._custom_question():
            actor.role = "moderator"  # the host knows the answer
            for p in self.players.values():
                if p.bot:
                    p.role = "observer"  # bots sit out custom questions
        now = time.time()
        self.brains = {p.id: make_brain(self.market, p.index, self.rng, p.bot_level, player_id=p.id)
                       for p in self.players.values() if p.bot and p.role == "player"}
        self._pause_bots(now)
        self.last_trade_at = now
        self.bot_review = []
        self.round += 1
        self.status = "running"
        self.phase = 1
        self.closing = False
        self.paused_left = None
        self.phase_ends_at = time.time() + s.phase_seconds
        self.events.append((None, {"t": "event", "kind": "start", "round": self.round}))
        self.dirty = True

    def advance(self, actor: Player) -> None:
        self._require_host(actor)
        if self.status != "running":
            raise GameError("No round is running")
        if self.paused_left is not None:
            self.set_pause(actor, False)
        self._next_phase()

    def set_pause(self, actor: Player, on: bool) -> None:
        """Tutorial rooms only: freeze the phase timer, news and bots while the player practises a step.
        Trading itself still works; bot clocks and pending markouts move on by the frozen time."""
        if not self.settings.tutorial:
            raise GameError("Only tutorial rooms can pause")
        self._require_host(actor)
        if self.status != "running":
            return
        now = time.time()
        if on and self.paused_left is None:
            self.paused_left = max(0.0, self.phase_ends_at - now)
            self._paused_at = now
            self.bot_plans = {}
        elif not on and self.paused_left is not None:
            gap = now - self._paused_at
            self.phase_ends_at = now + self.paused_left
            self.paused_left = None
            for d in (self.bot_next, self.bot_step_at):
                for k in d:
                    d[k] += gap
            for mk in self._markouts:
                mk["due"] += gap
        self.dirty = True

    def tick_clock(self, now: float) -> None:
        if self.status != "running" or self.paused_left is not None:
            return
        if self.market is not None and self.market.kind == "events" and not self.closing:
            seconds_in = self.settings.phase_seconds - max(0.0, self.phase_ends_at - now)
            for item in self.market.due(self.phase, seconds_in):
                self.info_version += 1
                self.events.append((None, {"t": "event", "kind": "news", "item": item.view()}))
                for pid in self.brains:
                    self._wake_bot(pid, now)
                self.dirty = True
        self._review_tick(now)
        if now >= self.phase_ends_at:
            self._next_phase()

    def _reference_price(self, cid: str) -> float | None:
        c, book = self.contract(cid), self.books[cid]
        bb, ba = book.best(BUY), book.best(SELL)
        if bb is not None and ba is not None:
            lo, hi = self.px(c, bb), self.px(c, ba)
            if self.market.kind == "fermi" and lo > 0:
                return math.sqrt(lo * hi)  # estimates span orders of magnitude: the geometric mid is the centre
            return (lo + hi) / 2
        if cid in self.last_px:
            return self.last_px[cid]
        for t in (bb, ba):
            if t is not None and t > 0:
                return self.px(c, t)
        return None

    def _next_phase(self) -> None:
        assert self.market is not None
        if self.closing or (self.phase >= self.settings.phases and self.settings.closing_seconds <= 0):
            if not self.closing:
                self.market.reveal_rest()  # everything still hidden, for the record
            self._settle()
            return
        if self.phase >= self.settings.phases:
            # Last phase over: everything still hidden comes out now (the last card or die, the last
            # news effects), then a closing period with no new information before settlement.
            self.closing = True
            self.phase_ends_at = time.time() + self.settings.closing_seconds
            reveal = self.market.reveal_rest()
            self.info_version += 1
            if reveal and self.settings.cancel_on_reveal:
                for book in self.books.values():
                    for p in self.players.values():
                        book.cancel_player(p.id)
            for brain in self.brains.values():
                brain.on_phase(self.market)
            self._pause_bots(time.time())
            self.events.append((None, {"t": "event", "kind": "closing", "reveal": reveal,
                                       "seconds": self.settings.closing_seconds}))
            self.dirty = True
            return
        self.phase += 1
        self.phase_ends_at = time.time() + self.settings.phase_seconds
        if self.market.kind == "fermi" and self.phase == 2:
            self._list_fermi_options()
        reveal = self.market.reveal_next()
        self.info_version += 1
        if reveal and self.settings.cancel_on_reveal:
            for book in self.books.values():
                for p in self.players.values():
                    book.cancel_player(p.id)
        for brain in self.brains.values():
            brain.on_phase(self.market)
        self._pause_bots(time.time())
        self.events.append((None, {"t": "event", "kind": "phase", "phase": self.phase, "reveal": reveal,
                                   "cancelled": bool(reveal and self.settings.cancel_on_reveal)}))
        self.dirty = True

    def _list_fermi_options(self) -> None:
        x = self._reference_price("main")
        if not x or x <= 0:
            if len(self.contracts) > 1:
                self._broadcast_info("The main market had no quotes, so the sub-markets will not list this round")
            return
        x = float(f"{x:.3g}")  # a readable strike: 3 significant digits
        ct.list_fermi_options(self.contracts, x, self.rng)
        for c in self.contracts:
            self.books.setdefault(c.id, OrderBook(self._oids))
        names = ", ".join(c.name for c in self.contracts[1:])
        self._broadcast_info(f"Reference price set at {ct.fmt_num(round(x, 4))}: the main multiplier is fixed" + (f"; {names} now trading" if names else ""))

    def _outcome(self):
        m = self.market
        if m.kind == "random":
            return m.items
        return m.value

    def _settle(self) -> None:
        assert self.market is not None
        self.paused_left = None
        self._review_tick(time.time(), final=True)
        self.closing = False
        outcome = self._outcome()
        main = self.contracts[0]
        if main.mult is None:  # estimation question that never got a reference price
            main.mult = ct.RISK_PER_LOT / max(abs(self.market.value), 1e-9)
        self.values = {c.id: c.payoff(outcome) for c in self.contracts if c.listed}
        self.status = "settled"
        results = []
        for p in self.players.values():
            if p.role != "player":
                continue
            by = {}
            for c in self.contracts:
                if not c.listed:
                    continue
                q, cash = p.pos.get(c.id, 0), p.cash.get(c.id, 0)
                if q or cash:
                    pnl = c.mult * (cash * c.tick + q * self.values[c.id])
                    by[c.id] = {"pos": q, "pnl": round(pnl, 2)}
            total = round(sum(v["pnl"] for v in by.values()), 2)
            results.append({"id": p.id, "name": p.name, "bot": p.bot, "position": p.position, "pnl": total,
                            "by_market": by, "volume": p.volume, "trades": p.trade_count})
        results.sort(key=lambda r: r["pnl"], reverse=True)
        for rank, r in enumerate(results, 1):
            r["rank"] = rank
            p = self.players[r["id"]]
            p.total_pnl = round(p.total_pnl + r["pnl"], 2)
            p.rounds += 1
            if rank == 1 and r["pnl"] > 0:
                p.wins += 1
        self.results = results
        self.bot_review = [
            {"name": self.players[pid].name, "history": [[round(x, 6) for x in ci] for ci in brain.history]}
            for pid, brain in self.brains.items() if pid in self.players
        ]
        self.brains = {}
        self.bot_plans = {}
        self.events.append((None, {"t": "event", "kind": "settled", "value": self.market.value}))
        self.dirty = True

    def back_to_lobby(self, actor: Player) -> None:
        self._require_host(actor)
        if self.status != "settled":
            raise GameError("The round is not over yet")
        self.status = "lobby"
        self.phase = 0
        self.dirty = True

    # ------------------------------------------------------------------ trading
    def _to_ticks(self, c: ct.Contract, price) -> int:
        try:
            price = float(price)
        except (TypeError, ValueError):
            raise GameError("Price must be a number")
        if not math.isfinite(price) or price < 0 or price > MAX_PRICE:
            raise GameError("Price out of range")
        ticks = round(price / c.tick)
        if abs(ticks * c.tick - price) > c.tick * 1e-6:
            raise GameError(f"{c.name} prices must be a multiple of {c.tick}")
        return ticks

    def _qty(self, qty) -> int:
        try:
            q = int(qty)
        except (TypeError, ValueError, OverflowError):
            raise GameError("Quantity must be a whole number")
        if q <= 0:
            raise GameError("Quantity must be greater than 0")
        if q > self.settings.max_order_qty:
            raise GameError(f"Max {self.settings.max_order_qty} lots per order")
        return q

    def _require_trader(self, p: Player) -> None:
        if self.status != "running":
            raise GameError("Trading is closed right now")
        if p.role != "player":
            raise GameError("The host cannot trade their own question" if p.role == "moderator" else "You are sitting out this round")

    def _check_limit(self, p: Player, c: ct.Contract, side: str, qty: int, open_buy: int, open_sell: int) -> None:
        lim, pos = self.settings.max_position, p.pos.get(c.id, 0)
        if side == BUY and pos + open_buy + qty > lim:
            raise GameError(f"{c.name}: over the ±{lim} position limit (resting orders count)")
        if side == SELL and -pos + open_sell + qty > lim:
            raise GameError(f"{c.name}: over the ±{lim} position limit (resting orders count)")

    def _open_orders(self, p: Player) -> int:
        return sum(len(b.player_orders(p.id)) for b in self.books.values())

    def place_order(self, p: Player, side: str, price, qty, ioc: bool = False, m: str = "main") -> None:
        self._require_trader(p)
        c = self._listed(m)
        if side not in (BUY, SELL):
            raise GameError("Side must be buy or sell")
        ticks, q = self._to_ticks(c, price), self._qty(qty)
        book = self.books[c.id]
        if not ioc and self._open_orders(p) >= MAX_OPEN_ORDERS:
            raise GameError(f"At most {MAX_OPEN_ORDERS} resting orders")
        self._check_limit(p, c, side, q, book.open_qty(p.id, BUY), book.open_qty(p.id, SELL))
        self._apply(c, book.submit(p.id, side, ticks, q, ioc=ioc))

    def quote(self, p: Player, bid: dict | None, ask: dict | None, m: str = "main") -> None:
        """Replace the player's resting orders in one market with a (one- or two-sided) quote."""
        self._require_trader(p)
        c = self._listed(m)
        legs = []
        for side, leg in ((BUY, bid), (SELL, ask)):
            if leg and not isinstance(leg, dict):
                raise GameError("Malformed quote")
            if leg:
                legs.append((side, self._to_ticks(c, leg.get("price")), self._qty(leg.get("qty"))))
        if not legs:
            raise GameError("Fill in at least one side of the quote")
        if len(legs) == 2 and legs[0][1] >= legs[1][1]:
            raise GameError("Bid must be below ask")
        for side, _, q in legs:
            self._check_limit(p, c, side, q, 0, 0)
        book = self.books[c.id]
        book.cancel_player(p.id)
        for side, ticks, q in legs:
            self._apply(c, book.submit(p.id, side, ticks, q))
        self.dirty = True

    def cancel(self, p: Player, order_id) -> None:
        try:
            oid = int(order_id)
        except (TypeError, ValueError):
            return
        for book in self.books.values():
            o = book.orders.get(oid)
            if o and o.player_id == p.id:
                book.cancel(oid)
                self.dirty = True
                return

    def cancel_at(self, p: Player, side: str, lo, hi, m: str = "main") -> None:
        """Cancel the player's orders in one market on one side with price in [lo, hi] (inclusive)."""
        if side not in (BUY, SELL) or not isinstance(m, str) or m not in self.books:
            return
        c = self.contract(m)
        try:
            lo_t, hi_t = math.floor(float(lo) / c.tick + 1e-9), math.ceil(float(hi) / c.tick - 1e-9)
        except (TypeError, ValueError):
            return
        book = self.books[m]
        for o in book.player_orders(p.id):
            if o.side == side and lo_t <= o.price <= hi_t:
                book.cancel(o.id)
                self.dirty = True

    def cancel_all(self, p: Player, m: str | None = None) -> None:
        for cid, book in self.books.items():
            if m in (None, cid) and book.cancel_player(p.id):
                self.dirty = True

    def _apply(self, c: ct.Contract, res: SubmitResult) -> None:
        for f in res.fills:
            buyer, seller = self.players[f.buyer_id], self.players[f.seller_id]
            notional = f.price * f.qty
            _update_avg(buyer, c.id, f.qty, f.price)
            _update_avg(seller, c.id, -f.qty, f.price)
            buyer.pos[c.id] = buyer.pos.get(c.id, 0) + f.qty
            buyer.cash[c.id] = buyer.cash.get(c.id, 0) - notional
            seller.pos[c.id] = seller.pos.get(c.id, 0) - f.qty
            seller.cash[c.id] = seller.cash.get(c.id, 0) + notional
            for pl in (buyer, seller):
                pl.volume += f.qty
                pl.trade_count += 1
            price = self.px(c, f.price)
            self.last_px[c.id] = price
            self.vol[c.id] = self.vol.get(c.id, 0) + f.qty
            rec = {"seq": len(self.trades) + 1, "ts": int(f.ts * 1000), "m": c.id, "price": price, "qty": f.qty,
                   "aggr": f.aggressor, "buyer": buyer.name, "seller": seller.name, "phase": self.phase}
            self.trades.append(rec)
            self._log_fill(c, rec, buyer, seller, f)
            show = self.settings.show_counterparties
            for pl, side, cp in ((buyer, BUY, seller), (seller, SELL, buyer)):
                fill = {"ts": rec["ts"], "m": c.id, "market": c.name, "side": side, "price": price, "qty": f.qty,
                        "cp": cp.name if show else None, "maker": (side != f.aggressor)}
                pl.fills.append(fill)
                del pl.fills[:-50]
                self.events.append((pl.id, {"t": "event", "kind": "fill", **fill}))
        self.last_activity = time.time()
        self.dirty = True
        if res.fills:
            self.last_trade_at = time.time()
            self._stir_bots(self.last_trade_at)

    # ------------------------------------------------------------------ post-round review
    # Everything here is recorded during the round but only sent to players after settlement.
    def _public_fair(self, cid: str) -> float | None:
        """What a contract was worth on public information at this moment (None for estimation
        questions, which have no objective value until settlement: the review uses the mid there)."""
        m = self.market
        if m is None or m.kind == "fermi":
            return None
        if self._fair_cache.get("v") != self.info_version:
            rng = self._fair_rng
            if m.kind == "events":
                from .events import simulate_final
                outcomes = [simulate_final(m, rng) for _ in range(FAIR_SAMPLES)]
            else:
                known = set(m.revealed)
                unknown = [i for i in range(m.count) if i not in known]
                if m.source == "cards":
                    seen = {(m.items[i]["value"], m.items[i]["suit"]) for i in known}
                    pool = [{"value": v, "suit": su} for v in range(1, 14) for su in range(4) if (v, su) not in seen]
                outcomes = []
                for _ in range(FAIR_SAMPLES):
                    items = list(m.items)
                    draws = rng.sample(pool, len(unknown)) if m.source == "cards" else \
                        [{"value": rng.randint(1, m.sides)} for _ in unknown]
                    for i, d in zip(unknown, draws):
                        items[i] = d
                    outcomes.append(items)
            vals = {c.id: sum(c.payoff(o) for o in outcomes) / len(outcomes) for c in self.contracts if c.listed}
            self._fair_cache = {"v": self.info_version, "vals": vals}
        return self._fair_cache["vals"].get(cid)

    def _mid(self, cid: str) -> float | None:
        c, book = self.contract(cid), self.books.get(cid)
        if book is None:
            return None
        bb, ba = book.best(BUY), book.best(SELL)
        if bb is not None and ba is not None:
            return (self.px(c, bb) + self.px(c, ba)) / 2
        return self.last_px.get(cid)

    def _log_fill(self, c: ct.Contract, rec: dict, buyer: Player, seller: Player, f) -> None:
        fair = self._public_fair(c.id)
        kind = "fair"
        if fair is None:
            fair, kind = self._mid(c.id), "mid"
        for pl, side in ((buyer, BUY), (seller, SELL)):
            maker = side != f.aggressor
            entry = {"ts": rec["ts"], "m": c.id, "side": side, "qty": f.qty, "price": rec["price"], "phase": self.phase,
                     "fair": None if fair is None else round(fair, 6), "fair_kind": kind, "maker": maker, "markout": None}
            log = self.round_fills.setdefault(pl.id, [])
            if len(log) < 2000:
                log.append(entry)
                if maker:
                    self._markouts.append({"entry": entry, "due": rec["ts"] / 1000 + MARKOUT_SECONDS})

    def _review_tick(self, now: float, final: bool = False) -> None:
        if self.status != "running":
            return
        # markouts: where the mid is MARKOUT_SECONDS after a passive fill (or at settlement, if sooner)
        keep = []
        for mk in self._markouts:
            if final or now >= mk["due"]:
                e = mk["entry"]
                mid = self._mid(e["m"])
                if mid is not None:
                    e["markout"] = round((mid - e["price"]) * (1 if e["side"] == BUY else -1), 6)
            else:
                keep.append(mk)
        self._markouts = keep
        if not final and now - self._arb_checked >= 0.5:
            self._arb_checked = now
            self._check_parity(now)

    def _check_parity(self, now: float) -> None:
        """Put-call parity on executable prices: call − put should equal main − strike."""
        ids = {c.id: c for c in self.contracts if c.listed}
        if not {"main", "call", "put"} <= ids.keys() or len(self.arbs) >= MAX_ARBS:
            return
        main, call, put = ids["main"], ids["call"], ids["put"]
        k = call.spec.get("k")
        if k is None or put.spec.get("k") != k:
            return
        def side(cid, s):
            t = self.books[cid].best(s)
            return None if t is None else self.px(self.contract(cid), t)
        sb, sa, cb, ca, pb, pa = (side("main", BUY), side("main", SELL), side("call", BUY), side("call", SELL),
                                  side("put", BUY), side("put", SELL))
        thr = max(1.0, 2 * main.tick)
        found = []
        if None not in (sb, ca, pb) and (sb - k) - (ca - pb) > thr:
            found.append(("sell_main", (sb - k) - (ca - pb),
                          f"Buy Call at {ca:g}, sell Put at {pb:g}, sell the main market at {sb:g}"))
        if None not in (sa, cb, pa) and (cb - pa) - (sa - k) > thr:
            found.append(("buy_main", (cb - pa) - (sa - k),
                          f"Sell Call at {cb:g}, buy Put at {pa:g}, buy the main market at {sa:g}"))
        for direction, gap, how in found:
            last = next((a for a in reversed(self.arbs) if a["dir"] == direction), None)
            if last and now * 1000 - last["ts"] < 5000:
                continue
            self.arbs.append({"ts": int(now * 1000), "phase": self.phase, "dir": direction, "gap": round(gap, 4),
                              "how": how, "k": k})

    def _review_for(self, p: Player) -> dict | None:
        """The player's own review (sent only after settlement)."""
        if self.status != "settled" or p.role != "player":
            return None
        fills = []
        edge_total, mk_pts, mk_lots = 0.0, 0.0, 0
        for e in self.round_fills.get(p.id, []):
            c = self.contract(e["m"])
            sign = 1 if e["side"] == BUY else -1
            mult = c.mult or 0.0
            edge = None if e["fair"] is None else round(mult * (e["fair"] - e["price"]) * sign * e["qty"], 3)
            if edge is not None:
                edge_total += edge
            mo = None if e["markout"] is None else round(mult * e["markout"] * e["qty"], 3)
            if mo is not None:
                mk_pts += mo
                mk_lots += e["qty"]
            fills.append({**e, "edge": edge, "markout_pts": mo})
        result = next((r for r in self.results if r["id"] == p.id), None)
        pnl = result["pnl"] if result else 0.0
        return {"fills": fills, "edge": round(edge_total, 2), "luck": round(pnl - edge_total, 2),
                "markout_per_lot": round(mk_pts / mk_lots, 3) if mk_lots else None, "maker_lots": mk_lots}

    # ------------------------------------------------------------------ bots
    # Each bot runs on its own clock. When it "thinks" it writes a short plan (cancel a stale bid,
    # post a new one, take a mispriced offer, ...) and carries it out one step at a time.
    def tick_bots(self, now: float) -> None:
        if self.status != "running" or not self.brains or self.connected_count == 0 or self.paused_left is not None:
            return
        speed = SPEEDS[self.settings.bot_speed]
        for pid, brain in list(self.brains.items()):
            p = self.players.get(pid)
            if p is None or p.role != "player":
                continue
            pace = self.bot_pace.get(pid, 1.0)
            plan = self.bot_plans.get(pid)
            if plan:
                if now >= self.bot_step_at.get(pid, 0):
                    step = plan.pop(0)
                    try:
                        self._bot_step(p, step)
                    except GameError:
                        pass
                    self.bot_step_at[pid] = now + self.rng.uniform(*speed["step"]) * pace * brain.level.react
                continue
            if now >= self.bot_next.get(pid, 0):
                restless = restlessness(now - self.last_trade_at)
                self.bot_next[pid] = now + self.rng.uniform(*speed["think"]) * pace * (1 - 0.7 * restless)
                self.bot_last_think[pid] = now
                plan = self._bot_think(p, brain)
                if plan:
                    self.bot_plans[pid] = plan
                    self.bot_step_at[pid] = now + self.rng.uniform(0.2, 0.8) * pace

    def _wake_bot(self, pid: str, now: float) -> None:
        """Something this bot cares about just happened (news): re-think after a short personal delay."""
        if pid not in self.brains:
            return
        pace = self.bot_pace.get(pid, 1.0) * SPEEDS[self.settings.bot_speed]["react"]
        when = now + self._reflex(pid, pace, event_delay)
        if when < self.bot_next.get(pid, math.inf):
            self.bot_next[pid] = when
            self.bot_plans.pop(pid, None)

    def _reflex(self, pid: str, pace: float, slow) -> float:
        """Delay before a bot reacts to new information: hard bots within about a second, others slower."""
        level = self.brains[pid].level
        if level.fast_reflex:
            return self.rng.uniform(0.4, 1.2) * pace
        return slow(self.rng, pace * level.react)

    def _stir_bots(self, now: float) -> None:
        """A trade just printed. Most bots notice and re-think after their own short delay, so the
        quick ones move first and the rest follow over the next few seconds."""
        for pid in self.brains:
            if self.rng.random() > 0.75:
                continue  # not everyone is watching every print
            pace = self.bot_pace.get(pid, 1.0) * SPEEDS[self.settings.bot_speed]["react"] * self.brains[pid].level.react
            when = max(now + event_delay(self.rng, pace), self.bot_last_think.get(pid, 0) + 0.8 * pace)
            if when < self.bot_next.get(pid, math.inf):
                self.bot_next[pid] = when
                self.bot_plans.pop(pid, None)  # drop a stale half-done plan; it re-plans from what it sees

    def _pause_bots(self, now: float) -> None:
        """New round or phase: drop half-done plans; each bot reacts after its own delay."""
        self.bot_plans = {}
        react = SPEEDS[self.settings.bot_speed]["react"]
        self.bot_next = {pid: now + self._reflex(pid, self.bot_pace.get(pid, 1.0) * react, reaction_delay)
                         for pid in self.brains}

    def _bot_think(self, p: Player, brain) -> list[tuple]:
        s = self.settings
        now = time.time()
        listed = [c for c in self.contracts if c.listed]
        est = brain.estimate(listed, self.rng)
        restless = restlessness(now - self.last_trade_at)
        level = brain.level
        if level.adapt:
            self._adapt_spreads(p, brain, est)
        takes, wants, probes, pulls = [], [], [], []
        for c in listed:
            book = self.books[c.id]
            bb, ba = book.best_other(BUY, p.id), book.best_other(SELL, p.id)
            mid = (self.px(c, bb) + self.px(c, ba)) / 2 if bb is not None and ba is not None else None
            flow = flow_pressure([t for t in self.trades[-200:] if t["m"] == c.id], int(now * 1000))
            push = brain.level.herd * self.bot_herd.get(p.id, 0.7) * flow
            pos = p.pos.get(c.id, 0)
            bid, ask, fair = brain.contract_quote(c, est[c.id], mid, push, pos / s.max_position, restless)
            max_t = int((100 if c.bounded else MAX_PRICE) / c.tick)
            bid_t = min(max(0, math.floor(bid / c.tick)), max_t - 1)
            ask_t = min(max(bid_t + 1, math.ceil(ask / c.tick)), max_t)
            size = min(s.max_order_qty, self.rng.choice(level.sizes))
            room_buy, room_sell = s.max_position - pos, s.max_position + pos
            sd = max(est[c.id][1], c.tick)
            # Someone is offering below what this bot would pay, or bidding above what it would sell for.
            def take_size(edge):  # hard bots size up with the mispricing
                return min(s.max_order_qty, max(1, min(5, 1 + int(edge * 4)))) if level.size_by_edge else size
            if ba is not None and ba <= bid_t and room_buy >= 1:
                edge = (bid_t - ba) * c.tick / sd
                takes.append((edge, c, BUY, ba, min(take_size(edge), room_buy)))
            if bb is not None and bb >= ask_t and room_sell >= 1:
                edge = (bb - ask_t) * c.tick / sd
                takes.append((edge, c, SELL, bb, min(take_size(edge), room_sell)))
            if bb is not None and ba is not None:
                probes.append((c, BUY if fair >= mid else SELL, ba if fair >= mid else bb, room_buy, room_sell))
            tol = max(1, round(0.25 * (ask_t - bid_t)))
            # Orders the new view says are too generous (a bid above where it would buy now, an offer
            # below where it would sell) get pulled first, in every market — orders are not cleared
            # when information comes out, so a stale quote is someone else's free lunch.
            pulls += [o.id for o in book.player_orders(p.id)
                      if (o.side == BUY and o.price > bid_t + tol) or (o.side == SELL and o.price < ask_t - tol)]
            wants.append((c, bid_t, ask_t, min(size, room_buy), min(size, room_sell), tol))
        if self.rng.random() >= level.pull_prob:
            pulls = []  # easy bots often leave yesterday's quotes in the book
        pulled = set(pulls)
        pull_steps = [("cancel", oid) for oid in pulls]
        if level.arb and self.rng.random() < 0.8:
            arb = self._parity_steps(p)
            if arb:
                return pull_steps + arb
        if takes:
            _, c, side, ticks, qty = max(takes, key=lambda t: t[0])
            mine = [o for o in self.books[c.id].player_orders(p.id) if o.side == side and o.id not in pulled]
            return pull_steps + [("cancel", o.id) for o in mine] + [("take", c.id, side, ticks, qty)]
        # Quiet market: sometimes probe with a small trade toward its own view, which wakes the others.
        if probes and self.rng.random() < 0.6 * restless:
            c, side, ticks, room_buy, room_sell = self.rng.choice(probes)
            qty = self.rng.randint(1, 2)
            if (room_buy if side == BUY else room_sell) >= qty:
                return pull_steps + [("take", c.id, side, ticks, qty)]
        # Otherwise fix the quotes that are missing or stale (at most two markets per decision);
        # leave a good side alone (keeps queue priority and stops the book from flickering).
        # Markets where this bot has nothing resting come first, so a fresh round fills in quickly.
        self.rng.shuffle(wants)
        wants.sort(key=lambda w: any(o.id not in pulled for o in self.books[w[0].id].player_orders(p.id)))
        plan: list[tuple] = list(pull_steps)
        touched = 0
        for c, bid_t, ask_t, bq, aq, tol in wants:
            mine = [o for o in self.books[c.id].player_orders(p.id) if o.id not in pulled]
            steps = []
            for side, target, qty in ((BUY, bid_t, bq), (SELL, ask_t, aq)):
                existing = [o for o in mine if o.side == side]
                if qty >= 1 and len(existing) == 1 and abs(existing[0].price - target) <= tol:
                    continue
                steps += [("cancel", o.id) for o in existing]
                if qty >= 1:
                    steps.append(("place", c.id, side, target, qty))
            if steps:
                plan += steps
                touched += 1
                if touched >= 3:
                    break
        return plan

    def _adapt_spreads(self, p: Player, brain, est: dict) -> None:
        """Hard bots: if the last few times a quote of theirs was hit the price moved against them,
        quote wider in that market (someone knows something); relax back as it stops happening."""
        recent: dict[str, list] = {}
        for e in self.round_fills.get(p.id, []):
            if e["maker"] and e["markout"] is not None:
                recent.setdefault(e["m"], []).append(e["markout"])
        for cid, (mean, sd) in est.items():
            xs = recent.get(cid, [])[-6:]
            if not xs:
                brain.widen[cid] = max(1.0, brain.widen.get(cid, 1.0) * 0.9)
                continue
            avg = sum(xs) / len(xs) / max(sd, 1e-9)
            brain.widen[cid] = 1.0 + min(1.5, max(0.0, -avg) * 1.5)

    def _parity_steps(self, p: Player) -> list[tuple]:
        """Three legs that lock in a put-call parity gap, one lot each, if the gap is wide enough."""
        ids = {c.id: c for c in self.contracts if c.listed}
        if not {"main", "call", "put"} <= ids.keys():
            return []
        main, k = ids["main"], ids["call"].spec.get("k")
        if k is None or ids["put"].spec.get("k") != k:
            return []
        lim = self.settings.max_position
        t = {(cid, side): self.books[cid].best_other(side, p.id) for cid in ("main", "call", "put") for side in (BUY, SELL)}
        px = lambda cid, side: None if t[(cid, side)] is None else self.px(ids[cid], t[(cid, side)])
        sb, sa, cb, ca, pb, pa = px("main", BUY), px("main", SELL), px("call", BUY), px("call", SELL), px("put", BUY), px("put", SELL)
        thr = max(1.0, 2 * main.tick)
        room = lambda cid, side: (lim - p.pos.get(cid, 0)) if side == BUY else (lim + p.pos.get(cid, 0))
        if None not in (sb, ca, pb) and (sb - k) - (ca - pb) > thr:
            legs = [("main", SELL, t[("main", BUY)]), ("call", BUY, t[("call", SELL)]), ("put", SELL, t[("put", BUY)])]
        elif None not in (sa, cb, pa) and (cb - pa) - (sa - k) > thr:
            legs = [("main", BUY, t[("main", SELL)]), ("call", SELL, t[("call", BUY)]), ("put", BUY, t[("put", SELL)])]
        else:
            return []
        if any(room(cid, side) < 1 for cid, side, _ in legs):
            return []
        return [("take", cid, side, ticks, 1) for cid, side, ticks in legs]

    def _bot_step(self, p: Player, step: tuple) -> None:
        kind = step[0]
        if kind == "cancel":
            self.cancel(p, step[1])
        elif kind == "place":
            _, cid, side, ticks, qty = step
            c = self.contract(cid)
            self.place_order(p, side, self.px(c, ticks), qty, m=cid)
        elif kind == "take":
            _, cid, side, ticks, qty = step
            c = self.contract(cid)
            best = self.books[cid].best_other(SELL if side == BUY else BUY, p.id)
            still_there = best is not None and (best <= ticks if side == BUY else best >= ticks)
            if still_there:  # someone may have been quicker
                self.place_order(p, side, self.px(c, ticks), qty, ioc=True, m=cid)

    # ------------------------------------------------------------------ views
    def px(self, c: ct.Contract, ticks: int) -> float:
        v = ticks * c.tick
        return int(round(v)) if c.tick >= 1 else round(v, 6)

    def public_trade(self, t: dict) -> dict:
        if self.settings.show_counterparties or self.status == "settled":
            return t
        return {k: v for k, v in t.items() if k not in ("buyer", "seller")}

    def _market_view(self, c: ct.Contract) -> dict:
        book = self.books.get(c.id)
        v = c.view()
        if book is not None:
            bb, ba = book.best(BUY), book.best(SELL)
            v.update(bids=[[self.px(c, p), q, n] for p, q, n in book.levels(BUY, BOOK_DEPTH)],
                     asks=[[self.px(c, p), q, n] for p, q, n in book.levels(SELL, BOOK_DEPTH)],
                     best_bid=self.px(c, bb) if bb is not None else None,
                     best_ask=self.px(c, ba) if ba is not None else None)
        else:
            v.update(bids=[], asks=[], best_bid=None, best_ask=None)
        v.update(last=self.last_px.get(c.id), volume=self.vol.get(c.id, 0),
                 value=self.values.get(c.id) if self.status == "settled" else None)
        return v

    def public_snapshot(self) -> dict:
        m = self.market
        s = self.settings
        live = self.status != "lobby" and m is not None
        snap = {
            "code": self.code,
            "status": self.status,
            "round": self.round,
            "host_id": self.host_id,
            "settings": asdict(s),
            "categories": CATEGORIES,
            "ticks": TICKS,
            "item_range": list(ITEM_RANGE),
            "catalog": ct.catalog(s.market, s.count),
            "presets": [{"name": n, "keys": ct.valid_extra(s.market, s.count, k)} for n, k in ct.PRESETS[s.market]],
            "max_extra": ct.MAX_EXTRA,
            "phase": self.phase,
            "phase_ends_at": int(self.phase_ends_at * 1000),
            "closing": self.closing,
            "paused_left": None if self.paused_left is None else int(self.paused_left * 1000),
            "now": int(time.time() * 1000),
            "market": m.describe() if live else None,
            "reveal": m.public_state() if live else None,
            "final": m.final_state() if live and self.status == "settled" else None,
            "markets": [self._market_view(c) for c in self.contracts] if live else [],
            "trade_count": len(self.trades),
            "players": [
                {"id": p.id, "name": p.name, "connected": p.connected, "role": p.role, "bot": p.bot,
                 "level": p.bot_level if p.bot else None,
                 "total_pnl": p.total_pnl, "rounds": p.rounds, "wins": p.wins}
                for p in sorted(self.players.values(), key=lambda p: p.index)
            ],
            "results": self.results if self.status == "settled" else None,
            "bot_review": self.bot_review if self.status == "settled" else None,
            "arbs": self.arbs if self.status == "settled" else None,
            "max_bots": MAX_BOTS,
        }
        # The custom question's answer/hints are secret: only the host sees them (via private_snapshot).
        for k in ("custom_question", "custom_answer", "custom_hints", "custom_unit"):
            snap["settings"][k] = ""
        return snap

    def private_snapshot(self, p: Player) -> dict:
        m = self.market
        hint = None
        if m and self.status != "lobby" and p.role == "player":
            hint = m.private_info(p.index)
        elif m and p.role == "moderator":
            hint = {"type": "answer", "value": m.value}
        orders = []
        for c in self.contracts:
            book = self.books.get(c.id)
            if book is None:
                continue
            for o in book.player_orders(p.id):
                orders.append({"id": o.id, "m": c.id, "side": o.side, "price": self.px(c, o.price), "qty": o.qty,
                               "remaining": o.remaining})
        tick_of = {c.id: c.tick for c in self.contracts}
        return {
            "id": p.id,
            "name": p.name,
            "role": p.role,
            "is_host": p.id == self.host_id,
            "pos": dict(p.pos),
            "cash": {cid: round(v * tick_of.get(cid, 1), 6) for cid, v in p.cash.items()},
            "avg": {cid: round(v * tick_of.get(cid, 1), 6) for cid, v in p.avg.items()},
            "volume": p.volume,
            "orders": orders,
            "hint": hint,
            "fills": p.fills[-30:],
            "review": self._review_for(p),
            "secret_settings": ({k: getattr(self.settings, k) for k in
                                 ("custom_question", "custom_answer", "custom_hints", "custom_unit")}
                                if p.id == self.host_id and not self._trading_host(p) else None),
        }

    # ------------------------------------------------------------------ helpers
    def _custom_question(self) -> bool:
        return self.settings.market == "fermi" and self.settings.fermi_mode == "custom"

    def _trading_host(self, p: Player) -> bool:
        """A trader who became host mid-round (the setter left) must not see the custom answer."""
        return self.status == "running" and p.role == "player"

    def _require_host(self, p: Player) -> None:
        if p.id != self.host_id:
            raise GameError("Only the host can do that")

    def _broadcast_info(self, text: str) -> None:
        self.events.append((None, {"t": "event", "kind": "info", "text": text}))
