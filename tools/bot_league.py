"""Bot league: how do the difficulty levels compare? python tools/bot_league.py [rounds per market]

Each room holds 2 easy, 2 normal and 2 hard bots (plus a silent human so bots run) and plays full
rounds on a fake clock. Prints the average points per round for each level, per market and overall.
"""
import random
import statistics
import sys
import time

sys.path.insert(0, ".")
from server.room import Room, Settings  # noqa: E402

clock = [1e6]
time.time = lambda: clock[0]


def play(market: str, seed: int, contracts: list) -> dict:
    extra = {"tick": 1} if market == "fermi" else {}
    room = Room("L", Settings.from_dict({"market": market, "phase_seconds": 30, "closing_seconds": 15,
                                         "contracts": contracts, **extra}), seed=seed)
    human = room.add_player("h")
    human.connected = True
    for level in ("easy", "easy", "normal", "normal", "hard", "hard"):
        room.add_bot(human, level)
    room.start(human)
    while room.status == "running":
        clock[0] += 0.25
        room.tick_bots(clock[0])
        room.tick_clock(clock[0])
    out = {}
    for r in room.results:
        p = room.players[r["id"]]
        if p.bot:
            out.setdefault(p.bot_level, []).append(r["pnl"])
    return out


def main(n: int) -> None:
    rng = random.Random(1)
    overall = {"easy": [], "normal": [], "hard": []}
    for market, contracts in (("cards", []), ("dice", ["call", "put", "binary"]), ("fermi", ["binary"]),
                              ("events", ["call", "put"])):
        per = {"easy": [], "normal": [], "hard": []}
        for _ in range(n):
            for lvl, xs in play(market, rng.randrange(10**9), contracts).items():
                per[lvl] += xs
                overall[lvl] += xs
        print(f"{market:7s} " + "  ".join(f"{k}: {statistics.fmean(v):+7.1f} ±{statistics.stdev(v) / len(v) ** .5:4.1f}"
                                         for k, v in per.items()))
    print("overall " + "  ".join(f"{k}: {statistics.fmean(v):+7.1f} ±{statistics.stdev(v) / len(v) ** .5:4.1f}"
                                 for k, v in overall.items()))


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 40)
