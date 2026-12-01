"""Game room: players, settings, phases, trading rules and settlement.

Everything here is synchronous and runs on the asyncio event loop thread, so a room
processes one action at a time and needs no locks. Networking lives in app.py; the
room only queues outgoing events in `self.events`.
"""
from __future__ import annotations

import math
import random
import secrets
import time
from dataclasses import asdict, dataclass, field

from .engine import BUY, SELL, OrderBook, SubmitResult
from .markets import FermiMarket, RandomSumMarket
from .questions import CATEGORIES

TICKS = [0.01, 0.05, 0.1, 0.25, 0.5, 1, 5, 10, 50, 100, 1000]
MAX_OPEN_ORDERS = 20
MAX_PRICE = 1e12
HARD_MAX_PLAYERS = 200


class GameError(Exception):
    """A rule violation that is reported back to the player who caused it."""


def _clamp_int(v, lo, hi, default):
    try:
        v = int(v)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, v))


@dataclass
class Settings:
    market: str = "cards"  # cards | dice | fermi
    count: int = 8  # number of cards / dice
    sides: int = 6
    private_hints: bool = True
    reveal_per_phase: int = 2
    fermi_mode: str = "bank"  # bank | custom
    fermi_category: str = "all"
    custom_question: str = ""
    custom_answer: str = ""
    custom_unit: str = ""
    custom_hints: str = ""
    phases: int = 4
    phase_seconds: int = 60
    tick: float = 1
    max_position: int = 50
    max_order_qty: int = 10
    cancel_on_reveal: bool = True
    show_counterparties: bool = False
    max_players: int = 50

    @classmethod
    def from_dict(cls, d: dict, base: "Settings | None" = None) -> "Settings":
        s = Settings(**asdict(base)) if base else Settings()
        if not isinstance(d, dict):
            return s
        if d.get("market") in ("cards", "dice", "fermi"):
            s.market = d["market"]
        s.count = _clamp_int(d.get("count", s.count), 2, 30, s.count)
        if s.market == "cards":
            s.count = min(s.count, 20)
        s.sides = _clamp_int(d.get("sides", s.sides), 2, 100, s.sides)
        s.phases = _clamp_int(d.get("phases", s.phases), 1, 10, s.phases)
        s.phase_seconds = _clamp_int(d.get("phase_seconds", s.phase_seconds), 10, 900, s.phase_seconds)
        s.reveal_per_phase = _clamp_int(d.get("reveal_per_phase", s.reveal_per_phase), 0, 10, s.reveal_per_phase)
        s.max_position = _clamp_int(d.get("max_position", s.max_position), 1, 100000, s.max_position)
        s.max_order_qty = _clamp_int(d.get("max_order_qty", s.max_order_qty), 1, 10000, s.max_order_qty)
        s.max_players = _clamp_int(d.get("max_players", s.max_players), 2, HARD_MAX_PLAYERS, s.max_players)
        for b in ("private_hints", "cancel_on_reveal", "show_counterparties"):
            if b in d:
                setattr(s, b, bool(d[b]))
        try:
            t = float(d.get("tick", s.tick))
            if t in TICKS:
                s.tick = int(t) if t >= 1 else t
        except (TypeError, ValueError):
            pass
        if d.get("fermi_mode") in ("bank", "custom"):
            s.fermi_mode = d["fermi_mode"]
        if d.get("fermi_category") in ["all", *CATEGORIES]:
            s.fermi_category = d["fermi_category"]
        for k, limit in (("custom_question", 300), ("custom_answer", 30), ("custom_unit", 20), ("custom_hints", 1000)):
            if k in d:
                setattr(s, k, str(d[k] or "")[:limit])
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
    position: int = 0
    cash_ticks: int = 0  # sum of (-price*qty for buys, +price*qty for sells), in ticks
    volume: int = 0
    trade_count: int = 0
    fills: list = field(default_factory=list)
    total_pnl: float = 0.0
    rounds: int = 0
    wins: int = 0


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
        self.market: RandomSumMarket | FermiMarket | None = None
        self.book = OrderBook()
        self.tick = self.settings.tick
        self.trades: list[dict] = []
        self.results: list[dict] = []
        self.used_questions: set[int] = set()
        self.events: list[tuple[str | None, dict]] = []  # (player_id or None for everyone, message)
        self.dirty = True
        self.created = time.time()
        self.last_activity = time.time()
        self._next_index = 0

    # ------------------------------------------------------------------ players
    def add_player(self, name: str) -> Player:
        name = " ".join(str(name or "").split())[:20] or "玩家"
        if len(self.players) >= self.settings.max_players:
            raise GameError(f"房间已满（上限 {self.settings.max_players} 人）")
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

    def player_by_token(self, token: str) -> Player | None:
        for p in self.players.values():
            if secrets.compare_digest(p.token, str(token or "")):
                return p
        return None

    def set_connected(self, p: Player, connected: bool) -> None:
        p.connected = connected
        p.last_seen = time.time()
        self.dirty = True

    def remove_player(self, actor: Player, target_id: str) -> None:
        self._require_host(actor)
        if self.status == "running":
            raise GameError("游戏进行中不能移除玩家")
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
            candidates = [p for p in self.players.values() if p.connected]
            if candidates:
                new = min(candidates, key=lambda p: p.index)
                if new.id != self.host_id:
                    self.host_id = new.id
                    self._broadcast_info(f"{new.name} 成为新的房主")
                    self.dirty = True
        if self.status == "lobby":
            gone = [p.id for p in self.players.values() if not p.connected and now - p.last_seen > 120]
            for pid in gone:
                del self.players[pid]
                self.dirty = True

    @property
    def connected_count(self) -> int:
        return sum(1 for p in self.players.values() if p.connected)

    # ------------------------------------------------------------------ lifecycle
    def update_settings(self, actor: Player, data: dict) -> None:
        self._require_host(actor)
        if self.status == "running":
            raise GameError("游戏进行中不能修改设置")
        self.settings = Settings.from_dict(data, self.settings)
        self.dirty = True

    def start(self, actor: Player) -> None:
        self._require_host(actor)
        if self.status == "running":
            raise GameError("游戏已经开始")
        s = self.settings
        if s.market == "fermi":
            if s.fermi_mode == "custom":
                if not s.custom_question.strip():
                    raise GameError("请填写自定义题目")
                try:
                    answer = float(s.custom_answer)
                    if not math.isfinite(answer):
                        raise ValueError
                except ValueError:
                    raise GameError("自定义答案必须是数字")
                hints = [h.strip() for h in s.custom_hints.splitlines() if h.strip()]
                self.market = FermiMarket(s.custom_question.strip(), answer, s.custom_unit.strip(), hints, "自定义")
            else:
                self.market, idx = FermiMarket.from_bank(self.rng, s.fermi_category, self.used_questions)
                self.used_questions.add(idx)
        else:
            self.market = RandomSumMarket(s.market, s.count, s.sides, s.reveal_per_phase, s.private_hints, self.rng)

        self.tick = s.tick
        self.book = OrderBook()
        self.trades = []
        self.results = []
        for p in self.players.values():
            p.position = p.cash_ticks = p.volume = p.trade_count = 0
            p.fills = []
            p.role = "player"
        if s.market == "fermi" and s.fermi_mode == "custom":
            actor.role = "moderator"  # the host knows the answer
        self.round += 1
        self.status = "running"
        self.phase = 1
        self.phase_ends_at = time.time() + s.phase_seconds
        self.events.append((None, {"t": "event", "kind": "start", "round": self.round}))
        self.dirty = True

    def advance(self, actor: Player) -> None:
        self._require_host(actor)
        if self.status != "running":
            raise GameError("游戏未在进行中")
        self._next_phase()

    def tick_clock(self, now: float) -> None:
        if self.status == "running" and now >= self.phase_ends_at:
            self._next_phase()

    def _next_phase(self) -> None:
        assert self.market is not None
        if self.phase >= self.settings.phases:
            self._settle()
            return
        self.phase += 1
        self.phase_ends_at = time.time() + self.settings.phase_seconds
        reveal = self.market.reveal_next()
        if reveal and self.settings.cancel_on_reveal:
            for p in self.players.values():
                self.book.cancel_player(p.id)
        self.events.append((None, {"t": "event", "kind": "phase", "phase": self.phase, "reveal": reveal,
                                   "cancelled": bool(reveal and self.settings.cancel_on_reveal)}))
        self.dirty = True

    def _settle(self) -> None:
        assert self.market is not None
        self.book = OrderBook()
        self.status = "settled"
        value = self.market.value
        results = []
        for p in self.players.values():
            if p.role != "player":
                continue
            pnl = round(p.cash_ticks * self.tick + p.position * value, 6)
            results.append({"id": p.id, "name": p.name, "position": p.position,
                            "cash": round(p.cash_ticks * self.tick, 6), "pnl": pnl,
                            "volume": p.volume, "trades": p.trade_count})
        results.sort(key=lambda r: r["pnl"], reverse=True)
        for rank, r in enumerate(results, 1):
            r["rank"] = rank
            p = self.players[r["id"]]
            p.total_pnl = round(p.total_pnl + r["pnl"], 6)
            p.rounds += 1
            if rank == 1 and r["pnl"] > 0:
                p.wins += 1
        self.results = results
        self.events.append((None, {"t": "event", "kind": "settled", "value": value}))
        self.dirty = True

    def back_to_lobby(self, actor: Player) -> None:
        self._require_host(actor)
        if self.status != "settled":
            raise GameError("本轮还没结束")
        self.status = "lobby"
        self.phase = 0
        self.dirty = True

    # ------------------------------------------------------------------ trading
    def _to_ticks(self, price) -> int:
        try:
            price = float(price)
        except (TypeError, ValueError):
            raise GameError("价格必须是数字")
        if not math.isfinite(price) or price < 0 or price > MAX_PRICE:
            raise GameError("价格超出范围")
        ticks = round(price / self.tick)
        if abs(ticks * self.tick - price) > self.tick * 1e-6:
            raise GameError(f"价格必须是最小变动单位 {self.tick} 的整数倍")
        return ticks

    def _qty(self, qty) -> int:
        try:
            q = int(qty)
        except (TypeError, ValueError):
            raise GameError("数量必须是整数")
        if q <= 0:
            raise GameError("数量必须大于 0")
        if q > self.settings.max_order_qty:
            raise GameError(f"单笔数量上限为 {self.settings.max_order_qty}")
        return q

    def _require_trader(self, p: Player) -> None:
        if self.status != "running":
            raise GameError("现在不能交易")
        if p.role != "player":
            raise GameError("主持人不能交易")

    def _check_limit(self, p: Player, side: str, qty: int, open_buy: int, open_sell: int) -> None:
        lim = self.settings.max_position
        if side == BUY and p.position + open_buy + qty > lim:
            raise GameError(f"超过持仓上限 ±{lim}（含挂单）")
        if side == SELL and -p.position + open_sell + qty > lim:
            raise GameError(f"超过持仓上限 ±{lim}（含挂单）")

    def place_order(self, p: Player, side: str, price, qty, ioc: bool = False) -> None:
        self._require_trader(p)
        if side not in (BUY, SELL):
            raise GameError("方向错误")
        ticks, q = self._to_ticks(price), self._qty(qty)
        if not ioc and len(self.book.player_orders(p.id)) >= MAX_OPEN_ORDERS:
            raise GameError(f"最多同时挂 {MAX_OPEN_ORDERS} 个单")
        self._check_limit(p, side, q, self.book.open_qty(p.id, BUY), self.book.open_qty(p.id, SELL))
        self._apply(self.book.submit(p.id, side, ticks, q, ioc=ioc))

    def quote(self, p: Player, bid: dict | None, ask: dict | None) -> None:
        """Replace all of the player's resting orders with a (one- or two-sided) quote."""
        self._require_trader(p)
        legs = []
        for side, leg in ((BUY, bid), (SELL, ask)):
            if leg:
                legs.append((side, self._to_ticks(leg.get("price")), self._qty(leg.get("qty"))))
        if not legs:
            raise GameError("请至少填写一边报价")
        if len(legs) == 2 and legs[0][1] >= legs[1][1]:
            raise GameError("买价必须低于卖价")
        for side, _, q in legs:
            self._check_limit(p, side, q, 0, 0)
        self.book.cancel_player(p.id)
        for side, ticks, q in legs:
            self._apply(self.book.submit(p.id, side, ticks, q))
        self.dirty = True

    def cancel(self, p: Player, order_id) -> None:
        try:
            oid = int(order_id)
        except (TypeError, ValueError):
            return
        o = self.book.orders.get(oid)
        if o and o.player_id == p.id:
            self.book.cancel(oid)
            self.dirty = True

    def cancel_all(self, p: Player) -> None:
        if self.book.cancel_player(p.id):
            self.dirty = True

    def _apply(self, res: SubmitResult) -> None:
        for f in res.fills:
            buyer, seller = self.players[f.buyer_id], self.players[f.seller_id]
            notional = f.price * f.qty
            buyer.position += f.qty
            buyer.cash_ticks -= notional
            seller.position -= f.qty
            seller.cash_ticks += notional
            for pl in (buyer, seller):
                pl.volume += f.qty
                pl.trade_count += 1
            price = self.px(f.price)
            rec = {"seq": len(self.trades) + 1, "ts": int(f.ts * 1000), "price": price, "qty": f.qty,
                   "aggr": f.aggressor, "buyer": buyer.name, "seller": seller.name, "phase": self.phase}
            self.trades.append(rec)
            show = self.settings.show_counterparties
            for pl, side, cp in ((buyer, BUY, seller), (seller, SELL, buyer)):
                fill = {"ts": rec["ts"], "side": side, "price": price, "qty": f.qty,
                        "cp": cp.name if show else None, "maker": (side != f.aggressor)}
                pl.fills.append(fill)
                del pl.fills[:-50]
                self.events.append((pl.id, {"t": "event", "kind": "fill", **fill}))
        self.last_activity = time.time()
        self.dirty = True

    # ------------------------------------------------------------------ views
    def px(self, ticks: int) -> float:
        v = ticks * self.tick
        return int(round(v)) if self.tick >= 1 else round(v, 4)

    def public_trade(self, t: dict) -> dict:
        if self.settings.show_counterparties or self.status == "settled":
            return t
        return {k: v for k, v in t.items() if k not in ("buyer", "seller")}

    def public_snapshot(self) -> dict:
        m = self.market
        bb, ba = self.book.best(BUY), self.book.best(SELL)
        snap = {
            "code": self.code,
            "status": self.status,
            "round": self.round,
            "host_id": self.host_id,
            "settings": asdict(self.settings),
            "categories": CATEGORIES,
            "ticks": TICKS,
            "phase": self.phase,
            "phase_ends_at": int(self.phase_ends_at * 1000),
            "now": int(time.time() * 1000),
            "market": m.describe() if m and self.status != "lobby" else None,
            "reveal": m.public_state() if m and self.status != "lobby" else None,
            "final": m.final_state() if m and self.status == "settled" else None,
            "tick": self.tick,
            "book": {
                "bids": [[self.px(p), q, n] for p, q, n in self.book.levels(BUY, 25)],
                "asks": [[self.px(p), q, n] for p, q, n in self.book.levels(SELL, 25)],
            },
            "best_bid": self.px(bb) if bb is not None else None,
            "best_ask": self.px(ba) if ba is not None else None,
            "last": self.trades[-1]["price"] if self.trades else None,
            "volume": sum(t["qty"] for t in self.trades),
            "trade_count": len(self.trades),
            "players": [
                {"id": p.id, "name": p.name, "connected": p.connected, "role": p.role,
                 "total_pnl": p.total_pnl, "rounds": p.rounds, "wins": p.wins}
                for p in sorted(self.players.values(), key=lambda p: p.index)
            ],
            "results": self.results if self.status == "settled" else None,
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
        return {
            "id": p.id,
            "name": p.name,
            "role": p.role,
            "is_host": p.id == self.host_id,
            "position": p.position,
            "cash": round(p.cash_ticks * self.tick, 6),
            "volume": p.volume,
            "orders": [{"id": o.id, "side": o.side, "price": self.px(o.price), "qty": o.qty,
                        "remaining": o.remaining} for o in self.book.player_orders(p.id)],
            "hint": hint,
            "fills": p.fills[-30:],
            "secret_settings": ({k: getattr(self.settings, k) for k in
                                 ("custom_question", "custom_answer", "custom_hints", "custom_unit")}
                                if p.id == self.host_id else None),
        }

    # ------------------------------------------------------------------ helpers
    def _require_host(self, p: Player) -> None:
        if p.id != self.host_id:
            raise GameError("只有房主可以这样做")

    def _broadcast_info(self, text: str) -> None:
        self.events.append((None, {"t": "event", "kind": "info", "text": text}))
