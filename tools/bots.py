"""Simple trading bots: load testing, or filling a room when few people are around.

  python -m tools.bots --code ABCD --n 20              # 20 bots join room ABCD
  python -m tools.bots --n 50 --create --start          # create a room, 50 bots, start it
  python -m tools.bots --url wss://your-host/ws --code ABCD --n 5

Bots quote around their own estimate (public info + their private card + noise)
and occasionally take liquidity that looks mispriced to them.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import random
import statistics
import time

import websockets


class Bot:
    def __init__(self, url: str, name: str, code: str | None, rng: random.Random, stats: dict):
        self.url, self.name, self.code, self.rng, self.stats = url, name, code, rng, stats
        self.pub: dict | None = None
        self.me: dict | None = None
        self.ws = None
        self.fermi_guess: float | None = None
        self.roster: list = []

    def estimate(self) -> float | None:
        p, me = self.pub, self.me
        if not p or p["status"] != "running" or not p["market"]:
            return None
        m = p["market"]
        if m["kind"] == "random":
            per = 7 if m["source"] == "cards" else (p["settings"]["sides"] + 1) / 2
            revealed = {r["slot"] for r in p["reveal"]["revealed"]}
            est = p["reveal"]["revealed_sum"] + (m["count"] - len(revealed)) * per
            hint = me.get("hint") if me else None
            if hint and hint.get("type") == "item" and hint["slot"] not in revealed:
                est += hint["value"] - per
            return est
        # Estimation question: anchor on the market if there is one, otherwise a wild guess.
        bb, ba = p["best_bid"], p["best_ask"]
        if bb is not None and ba is not None:
            return (bb + ba) / 2 * self.rng.uniform(0.95, 1.05)
        if self.fermi_guess is None:
            self.fermi_guess = 10 ** self.rng.uniform(1, 4)
        return self.fermi_guess

    def snap(self, v: float) -> float:
        tick = self.pub["tick"]
        return round(round(v / tick) * tick, 6)

    async def act(self) -> None:
        while True:
            await asyncio.sleep(self.rng.uniform(0.8, 2.5))
            est = self.estimate()
            if est is None or self.me is None or self.me["role"] != "player":
                continue
            p = self.pub
            s = p["settings"]
            tick = p["tick"]
            width = max(tick, abs(est) * 0.04, 2 * tick) * self.rng.uniform(0.6, 1.6)
            skew = -self.me["position"] / max(1, s["max_position"]) * width
            fair = est + skew + self.rng.gauss(0, width / 3)
            bid, ask = self.snap(fair - width / 2), self.snap(fair + width / 2)
            if ask <= bid:
                ask = self.snap(bid + tick)
            qty = lambda: self.rng.randint(1, max(1, min(5, s["max_order_qty"])))
            pos, lim = self.me["position"], s["max_position"]
            r = self.rng.random()
            if r < 0.25 and p["best_ask"] is not None and p["best_ask"] < fair and pos < lim - 5:
                msg = {"t": "order", "side": "buy", "price": p["best_ask"], "qty": qty(), "ioc": True}
            elif r < 0.5 and p["best_bid"] is not None and p["best_bid"] > fair and pos > -lim + 5:
                msg = {"t": "order", "side": "sell", "price": p["best_bid"], "qty": qty(), "ioc": True}
            else:
                msg = {"t": "quote",
                       "bid": {"price": max(0, bid), "qty": qty()} if pos < lim - 5 else None,
                       "ask": {"price": ask, "qty": qty()} if pos > -lim + 5 else None}
                if not msg["bid"] and not msg["ask"]:
                    continue
            self.stats["sent"] += 1
            await self.ws.send(json.dumps(msg))

    async def run(self, create: bool, start: bool, ready: asyncio.Event | None, code_box: list) -> None:
        async with websockets.connect(self.url, max_size=2 ** 22) as ws:
            self.ws = ws
            if create:
                await ws.send(json.dumps({"t": "create", "name": self.name}))
            else:
                await ready.wait() if ready else None
                await ws.send(json.dumps({"t": "join", "code": self.code or code_box[0], "name": self.name}))
            actor = asyncio.create_task(self.act())
            started = False
            try:
                async for raw in ws:
                    self.stats["recv"] += 1
                    self.stats["bytes"] += len(raw)
                    m = json.loads(raw)
                    if m["t"] == "joined" and create:
                        code_box.append(m["code"])
                        print(f"room created: {m['code']}")
                        await ws.send(json.dumps({"t": "settings", "settings": {
                            "max_players": self.stats["expected"], "phase_seconds": 30}}))
                        if ready:
                            ready.set()
                    elif m["t"] == "state":
                        lag = time.time() * 1000 - m["pub"]["now"]
                        self.stats["lag"].append(lag)
                        self.pub, self.me = m["pub"], m["me"]
                        if "roster" in m:
                            self.roster = m["roster"]
                        if create and start and not started and m["pub"]["status"] == "lobby" \
                                and len(self.roster) >= self.stats["expected"]:
                            started = True
                            await ws.send(json.dumps({"t": "start"}))
                    elif m["t"] == "error":
                        self.stats["errors"] += 1
            finally:
                actor.cancel()


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="ws://127.0.0.1:8000/ws")
    ap.add_argument("--code", help="room code to join")
    ap.add_argument("--n", type=int, default=10)
    ap.add_argument("--create", action="store_true", help="first bot creates a room and is host")
    ap.add_argument("--start", action="store_true", help="with --create: start once all bots joined")
    ap.add_argument("--seconds", type=float, default=0, help="stop after this many seconds (0 = run forever)")
    args = ap.parse_args()
    if not args.code and not args.create:
        ap.error("give --code or --create")

    stats = {"sent": 0, "recv": 0, "bytes": 0, "errors": 0, "lag": [], "expected": args.n}
    rng = random.Random()
    ready = asyncio.Event() if args.create else None
    code_box: list = []
    bots = [Bot(args.url, f"bot{i:02d}", args.code, random.Random(rng.random()), stats) for i in range(args.n)]
    tasks = [asyncio.create_task(b.run(args.create and i == 0, args.start, ready, code_box))
             for i, b in enumerate(bots)]

    async def report():
        t0 = time.time()
        while True:
            await asyncio.sleep(5)
            lag = stats["lag"][-2000:]
            p50 = statistics.median(lag) if lag else 0
            p95 = sorted(lag)[int(len(lag) * 0.95)] if lag else 0
            dt = time.time() - t0
            print(f"[{dt:5.0f}s] bots={args.n} sent={stats['sent']} recv={stats['recv']} "
                  f"({stats['bytes'] / dt / 1024:.0f} KB/s) rule-rejects={stats['errors']} "
                  f"state lag p50={p50:.0f}ms p95={p95:.0f}ms")

    rep = asyncio.create_task(report())
    if args.seconds:
        await asyncio.sleep(args.seconds)
        for t in tasks:
            t.cancel()
    else:
        await asyncio.gather(*tasks, return_exceptions=True)
    rep.cancel()


if __name__ == "__main__":
    asyncio.run(main())
