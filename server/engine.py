"""Limit order book with price-time priority matching.

Prices are integers in *ticks* (the room converts to/from display prices),
so there is no floating point comparison anywhere in the matching logic.
"""
from __future__ import annotations

import bisect
import itertools
import time
from collections import deque
from dataclasses import dataclass

BUY = "buy"
SELL = "sell"
SIDES = (BUY, SELL)


@dataclass
class Order:
    id: int
    player_id: str
    side: str
    price: int  # ticks
    qty: int
    remaining: int
    ts: float


@dataclass
class Fill:
    trade_id: int
    price: int  # ticks
    qty: int
    buyer_id: str
    seller_id: str
    aggressor: str  # side of the incoming order
    resting_order_id: int
    ts: float


@dataclass
class SubmitResult:
    order: Order | None  # the resting remainder, if any
    fills: list[Fill]
    self_cancelled: list[Order]  # own resting orders removed by self-trade prevention
    filled_qty: int


class OrderBook:
    def __init__(self, ids: "itertools.count | None" = None) -> None:
        """ids: share one order-id sequence across several books so ids are unique per room."""
        self._levels: dict[str, dict[int, deque[Order]]] = {BUY: {}, SELL: {}}
        # Sorted ascending. Best bid = last element, best ask = first element.
        self._prices: dict[str, list[int]] = {BUY: [], SELL: []}
        self.orders: dict[int, Order] = {}
        self._by_player: dict[str, set[int]] = {}
        self._order_ids = ids if ids is not None else itertools.count(1)
        self._trade_ids = itertools.count(1)

    # ---- queries -------------------------------------------------------
    def best(self, side: str) -> int | None:
        prices = self._prices[side]
        if not prices:
            return None
        return prices[-1] if side == BUY else prices[0]

    def best_other(self, side: str, player_id: str) -> int | None:
        """Best price on a side, ignoring levels made up only of this player's own orders."""
        prices = self._prices[side]
        for p in (reversed(prices) if side == BUY else prices):
            if any(o.player_id != player_id for o in self._levels[side][p]):
                return p
        return None

    def levels(self, side: str, depth: int = 20) -> list[tuple[int, int, int]]:
        """[(price_ticks, total_qty, order_count)] best first."""
        prices = self._prices[side]
        ordered = reversed(prices) if side == BUY else iter(prices)
        out = []
        for p in itertools.islice(ordered, depth):
            q = self._levels[side][p]
            out.append((p, sum(o.remaining for o in q), len(q)))
        return out

    def player_orders(self, player_id: str) -> list[Order]:
        ids = self._by_player.get(player_id, ())
        return sorted((self.orders[i] for i in ids), key=lambda o: o.id)

    def open_qty(self, player_id: str, side: str) -> int:
        return sum(o.remaining for o in self.player_orders(player_id) if o.side == side)

    # ---- mutations -----------------------------------------------------
    def submit(self, player_id: str, side: str, price: int, qty: int, ioc: bool = False) -> SubmitResult:
        if side not in SIDES:
            raise ValueError("bad side")
        if qty <= 0:
            raise ValueError("qty must be positive")
        now = time.time()
        opp = SELL if side == BUY else BUY
        remaining = qty
        fills: list[Fill] = []
        self_cancelled: list[Order] = []

        def crosses(level_price: int) -> bool:
            return level_price <= price if side == BUY else level_price >= price

        while remaining > 0:
            best = self.best(opp)
            if best is None or not crosses(best):
                break
            queue = self._levels[opp][best]
            while queue and remaining > 0:
                resting = queue[0]
                if resting.player_id == player_id:
                    # Self-trade prevention: cancel the resting order and keep going.
                    queue.popleft()
                    self._forget(resting)
                    self_cancelled.append(resting)
                    continue
                n = min(remaining, resting.remaining)
                remaining -= n
                resting.remaining -= n
                buyer, seller = (player_id, resting.player_id) if side == BUY else (resting.player_id, player_id)
                fills.append(Fill(next(self._trade_ids), best, n, buyer, seller, side, resting.id, now))
                if resting.remaining == 0:
                    queue.popleft()
                    self._forget(resting)
            if not queue:
                self._remove_level(opp, best)

        rested = None
        if remaining > 0 and not ioc:
            rested = Order(next(self._order_ids), player_id, side, price, qty, remaining, now)
            self._add(rested)
        return SubmitResult(rested, fills, self_cancelled, qty - remaining)

    def cancel(self, order_id: int) -> Order | None:
        o = self.orders.get(order_id)
        if o is None:
            return None
        queue = self._levels[o.side][o.price]
        queue.remove(o)
        self._forget(o)
        if not queue:
            self._remove_level(o.side, o.price)
        return o

    def cancel_player(self, player_id: str) -> list[Order]:
        return [o for o in (self.cancel(i) for i in list(self._by_player.get(player_id, ()))) if o]

    def clear(self) -> None:
        self.__init__()

    # ---- internals -----------------------------------------------------
    def _add(self, o: Order) -> None:
        levels = self._levels[o.side]
        if o.price not in levels:
            levels[o.price] = deque()
            bisect.insort(self._prices[o.side], o.price)
        levels[o.price].append(o)
        self.orders[o.id] = o
        self._by_player.setdefault(o.player_id, set()).add(o.id)

    def _forget(self, o: Order) -> None:
        self.orders.pop(o.id, None)
        ids = self._by_player.get(o.player_id)
        if ids is not None:
            ids.discard(o.id)
            if not ids:
                del self._by_player[o.player_id]

    def _remove_level(self, side: str, price: int) -> None:
        del self._levels[side][price]
        prices = self._prices[side]
        i = bisect.bisect_left(prices, price)
        if i < len(prices) and prices[i] == price:
            prices.pop(i)
