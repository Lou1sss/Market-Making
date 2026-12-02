"""Fuzz full games: python tools/fuzz_games.py . 300  (bots + random humans, checks invariants)."""
"""Play many full games with bots + random humans on a fake clock and check invariants."""
import json, math, random, sys, time, traceback
sys.path.insert(0, sys.argv[1])
from server import contracts as ct
from server.room import Room, Settings, GameError
from server.engine import BUY, SELL

clock = [1e6]
time.time = lambda: clock[0]
problems = []

def check(room, where):
    s = room.settings
    for c in room.contracts:
        if c.id not in room.books: continue
        ps = list(room.players.values())
        if sum(p.pos.get(c.id, 0) for p in ps) != 0: problems.append((where, "pos not zero-sum", c.id))
        if abs(sum(p.cash.get(c.id, 0) for p in ps)) > 1e-6: problems.append((where, "cash not zero-sum", c.id))
        book = room.books[c.id]
        for p in ps:
            pos = p.pos.get(c.id, 0)
            if pos + book.open_qty(p.id, BUY) > s.max_position or -pos + book.open_qty(p.id, SELL) > s.max_position:
                problems.append((where, "limit breached", c.id, p.name, pos))
            if (pos == 0) != (c.id not in p.avg):
                problems.append((where, "avg presence mismatch", c.id, p.name, pos, p.avg.get(c.id)))
        bb, ba = book.best(BUY), book.best(SELL)
        if bb is not None and ba is not None and bb >= ba: problems.append((where, "crossed book", c.id, bb, ba))
    pub = room.public_snapshot()
    try:
        json.dumps(pub, allow_nan=False, ensure_ascii=False)
        for p in room.players.values():
            json.dumps(room.private_snapshot(p), allow_nan=False, ensure_ascii=False)
    except Exception as e:
        problems.append((where, "snapshot not JSON-safe", repr(e)))

def replay_avg(room, p):
    """Independent average-price replay from the player's fills (only reliable if <=50 fills)."""
    out = {}
    for cid in {f["m"] for f in p.fills}:
        q, avg = 0, None
        for f in p.fills:
            if f["m"] != cid: continue
            d = f["qty"] if f["side"] == "buy" else -f["qty"]
            new = q + d
            if new == 0: avg = None
            elif q == 0 or (q > 0) != (new > 0): avg = f["price"]
            elif abs(new) > abs(q): avg = (avg * abs(q) + f["price"] * abs(d)) / abs(new)
            q = new
        out[cid] = avg
    return out

def human_action(room, rng, p):
    listed = [c for c in room.contracts if c.listed]
    c = rng.choice(listed)
    book = room.books[c.id]
    ref = room._reference_price(c.id) or (c.mean if c.mean else 10)
    def price():
        x = max(0, ref + rng.gauss(0, max(c.sd, abs(ref) * 0.2, c.tick)))
        if c.bounded: x = min(100, x)
        if rng.random() < 0.05: return rng.choice([-1, "abc", None, 1e30, float("nan"), "1e5", ref + c.tick / 3])
        return round(x / c.tick) * c.tick
    r = rng.random()
    if r < 0.45: room.place_order(p, rng.choice([BUY, SELL, "x"]), price(), rng.choice([1, 1, 2, 3, 0, 11, "2"]), ioc=rng.random() < 0.2, m=rng.choice([c.id] * 9 + ["nope"]))
    elif r < 0.65:
        a, b = sorted([price(), price()], key=lambda v: v if isinstance(v, (int, float)) and not (isinstance(v, float) and math.isnan(v)) else 0)
        room.quote(p, {"price": a, "qty": rng.randint(1, 3)} if rng.random() < 0.9 else None, {"price": b, "qty": rng.randint(1, 3)} if rng.random() < 0.9 else None, m=c.id)
    elif r < 0.75:
        mine = book.player_orders(p.id)
        room.cancel(p, rng.choice(mine).id if mine else rng.choice([None, "x", 99999]))
    elif r < 0.85: room.cancel_at(p, rng.choice([BUY, SELL]), price(), price(), m=c.id)
    else: room.cancel_all(p, rng.choice([None, c.id]))

def play(seed):
    rng = random.Random(seed)
    market = rng.choice(["cards", "dice", "fermi", "events"])
    cat = [x["key"] for x in ct.catalog(market, 5)]
    settings = {"market": market, "count": rng.randint(3, 8), "sides": rng.choice([4, 6, 10, 20]),
                "phase_seconds": rng.choice([10, 20, 45]), "max_position": rng.choice([3, 10, 20]),
                "max_order_qty": rng.choice([1, 5, 10]), "cancel_on_reveal": rng.random() < 0.3,
                "private_hints": rng.random() < 0.3, "bot_speed": rng.choice(["slow", "normal", "fast"]),
                "event_rate": rng.choice(["low", "mid", "high"]), "tick": rng.choice([0.1, 1, 10]),
                "phases": rng.randint(1, 6)}
    room = Room("F", Settings.from_dict(settings), seed=seed)
    humans = [room.add_player(f"h{i}") for i in range(rng.randint(1, 4))]
    for h in humans: h.connected = True
    room.update_settings(humans[0], {"contracts": rng.sample(cat, rng.randint(0, min(5, len(cat))))})
    for _ in range(rng.randint(0, 8)): room.add_bot(humans[0], rng.choice(["easy", "normal", "hard", "mixed"]))
    for rnd in range(2):
        room.start(humans[0])
        where = (seed, market, rnd)
        steps = 0
        while room.status == "running":
            clock[0] += rng.choice([0.05, 0.25, 0.5])
            room.tick_bots(clock[0]); room.tick_clock(clock[0])
            if rng.random() < 0.3:
                try: human_action(room, rng, rng.choice(humans))
                except GameError: pass
            if rng.random() < 0.002 and room.status == "running": room.advance(humans[0])
            steps += 1
            if steps % 50 == 0: check(room, where)
            room.events.clear()
        check(room, where)
        total = sum(r["pnl"] for r in room.results)
        if abs(total) > 0.05 * max(1, len(room.results)): problems.append((where, "settlement not zero-sum", total))
        for p in room.players.values():
            if len(p.fills) < 50 and p.trade_count == len(p.fills):
                rep = replay_avg(room, p)
                for cid, avg in rep.items():
                    got = p.avg.get(cid)
                    got = None if got is None else got * room.contract(cid).tick
                    if (avg is None) != (got is None) or (avg is not None and abs(avg - got) > 1e-6 * max(1, abs(avg))):
                        problems.append((where, "avg mismatch", cid, p.name, avg, got))
        room.back_to_lobby(humans[0])
    return len(room.trades)

n = int(sys.argv[2]) if len(sys.argv) > 2 else 200
trades = 0
for seed in range(n):
    try:
        trades += play(seed)
    except Exception:
        problems.append((seed, "EXCEPTION", traceback.format_exc()))
print(f"games: {n * 2}, trades in last rounds total: {trades}")
seen = set()
for pr in problems:
    key = pr[1]
    if key in seen and key != "EXCEPTION": continue
    seen.add(key)
    print(pr if key != "EXCEPTION" else f"{pr[0]} EXCEPTION\n{pr[2]}")
print("problem count:", len(problems))
