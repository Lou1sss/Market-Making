import itertools
import math
import random
import statistics
import time

import pytest

from server.botbrain import LEVELS, FermiBrain, SumBrain, Z90
from server.markets import FermiMarket, RandomSumMarket
from server.room import MAX_BOTS, GameError, Room, Settings


def fermi(answer=1538.0, bounds=((1000, None), (1500, 1600))):
    return FermiMarket("q", answer, "", ["h1", "h2"], bounds=list(bounds))


def test_add_bot_rules():
    room = Room("T", Settings())
    host, other = room.add_player("h"), room.add_player("o")
    with pytest.raises(GameError):
        room.add_bot(other)
    for _ in range(MAX_BOTS):
        room.add_bot(host)
    with pytest.raises(GameError):
        room.add_bot(host)
    bots = [p for p in room.players.values() if p.bot]
    assert len({p.name for p in bots}) == MAX_BOTS
    assert all(p.connected and p.token == "" for p in bots)
    assert room.player_by_token("") is None  # nobody can log in as a bot
    host.connected, other.connected = True, False
    assert room.connected_count == 1  # bots don't keep a room alive
    room.start(host)
    with pytest.raises(GameError):
        room.add_bot(host)


def test_bots_never_become_host():
    room = Room("T", Settings())
    host = room.add_player("h")
    room.add_bot(host)
    host.connected, host.last_seen = False, 0
    room.housekeeping(time.time())
    assert room.host_id == host.id


def test_opening_interval_is_calibrated_and_wide():
    hits, ratios = 0, []
    for seed in range(2000):
        b = FermiBrain(fermi(), random.Random(seed), LEVELS["normal"])
        lo, mid, hi = b.ci()
        hits += lo <= 1538 <= hi
        ratios.append(abs(math.log(mid / 1538)))
    assert 0.87 < hits / 2000 < 0.93
    within3 = sum(r < math.log(3) for r in ratios) / len(ratios)
    assert 0.6 < within3 < 0.75  # ~2/3 of opening guesses within x/÷3


def test_two_sided_hint_pulls_belief_inside():
    m = fermi()
    for seed in range(200):
        b = FermiBrain(m, random.Random(seed), LEVELS["normal"])
        b.apply_bounds(1500, 1600)
        lo, mid, hi = b.ci()
        assert 1500 <= mid <= 1600 and hi / lo < 1.2


def test_one_sided_hint_only_moves_violators():
    m = fermi()
    rng = random.Random(1)
    b = FermiBrain(m, rng, LEVELS["normal"])
    b.mu, b.sigma = math.log(5000), 1.0
    b.apply_bounds(1000, None)
    assert b.mu == math.log(5000)  # already consistent: untouched
    b.mu = math.log(200)
    b.apply_bounds(1000, None)
    assert b.ci()[1] > 1000


def test_phases_narrow_the_interval():
    m = fermi()
    widths = [[] for _ in range(3)]
    for seed in range(300):
        b = FermiBrain(m, random.Random(seed), LEVELS["normal"])
        widths[0].append(math.log(b.ci()[2] / b.ci()[0]))
        m.revealed = 0
        b.bounds_applied = 0
        for k in (1, 2):
            m.revealed = k
            b.on_phase(m)
            widths[k].append(math.log(b.ci()[2] / b.ci()[0]))
    med = [statistics.median(w) for w in widths]
    assert med[0] > med[1] > med[2]


def test_sum_brain_matches_brute_force_for_dice():
    m = RandomSumMarket("dice", 3, 6, 1, True, random.Random(4))
    b = SumBrain(m, 0, random.Random(0), LEVELS["normal"])
    seen = b.hint["slot"]
    sums = [m.items[seen]["value"] + a + c for a, c in itertools.product(range(1, 7), repeat=2)]
    mean, sd = b.stats()
    assert mean == pytest.approx(statistics.mean(sums))
    assert sd == pytest.approx(statistics.pstdev(sums))


def test_sum_brain_cards_uses_remaining_deck():
    m = RandomSumMarket("cards", 2, 6, 1, True, random.Random(9))
    b = SumBrain(m, 0, random.Random(0), LEVELS["normal"])
    seen = m.items[b.hint["slot"]]["value"]
    pool = [v for v in range(1, 14) for _ in range(4)]
    pool.remove(seen)
    mean, sd = b.stats()
    assert mean == pytest.approx(seen + statistics.mean(pool))
    assert sd == pytest.approx(statistics.pstdev(pool))


@pytest.mark.parametrize("market", ["cards", "dice", "fermi", "events"])
def test_bot_round_trades_and_settles_zero_sum(market, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    room = Room("SIM", Settings.from_dict({"market": market, "phases": 3, "phase_seconds": 30,
                                           "tick": 0.1 if market == "fermi" else 1}), seed=5)
    human = room.add_player("h")
    human.connected = True
    for _ in range(6):
        room.add_bot(human)
    room.start(human)
    while room.status == "running":
        clock[0] += 0.25
        room.tick_bots(clock[0])
        room.tick_clock(clock[0])
    assert room.trades
    assert abs(sum(r["pnl"] for r in room.results)) < 0.01 * len(room.results) * len(room.contracts) + 1e-6
    assert all(abs(q) <= room.settings.max_position for p in room.players.values() for q in p.pos.values())
    review = room.public_snapshot()["bot_review"]
    assert len(review) == 6 and all(len(r["history"]) == room.settings.phases + 1 for r in review)  # + closing
    assert all(lo <= mid <= hi for r in review for lo, mid, hi in r["history"])


def _running_room_with_bot(monkeypatch, **settings):
    clock = [1000.0]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    room = Room("T", Settings.from_dict({"market": "cards", **settings}), seed=2)
    human = room.add_player("h")
    human.connected = True
    room.add_bot(human)
    room.start(human)
    bot = next(p for p in room.players.values() if p.bot)
    return room, bot, clock


def test_bot_speed_setting():
    assert Settings.from_dict({"bot_speed": "slow"}).bot_speed == "slow"
    assert Settings.from_dict({"bot_speed": "warp"}).bot_speed == "normal"


def _run(room, clock, seconds, dt=0.1):
    end = clock[0] + seconds
    while clock[0] < end:
        clock[0] += dt
        room.tick_bots(clock[0])


def test_bots_wait_before_reacting_and_after_each_phase(monkeypatch):
    room, bot, clock = _running_room_with_bot(monkeypatch)
    _run(room, clock, 1.0)
    assert not room.book.player_orders(bot.id)  # nobody reacts in under ~1s
    _run(room, clock, 40)
    assert room.book.player_orders(bot.id)
    room._next_phase()
    assert room.bot_next[bot.id] > clock[0] + 1 and not room.bot_plans


def test_bot_places_orders_one_step_at_a_time(monkeypatch):
    room, bot, clock = _running_room_with_bot(monkeypatch)
    plan = room._bot_think(bot, room.brains[bot.id])
    assert plan and all(st[0] == "place" for st in plan)
    n = len(plan)
    room.bot_plans[bot.id], room.bot_next[bot.id] = plan, clock[0] + 999
    room.bot_step_at[bot.id] = clock[0]
    room.tick_bots(clock[0])
    assert room._open_orders(bot) == 1  # the other legs come later
    _run(room, clock, 3 * n)
    assert room._open_orders(bot) == n


def test_bot_keeps_a_quote_that_is_still_good(monkeypatch):
    room, bot, clock = _running_room_with_bot(monkeypatch)
    brain = room.brains[bot.id]
    for _ in range(3):
        for step in room._bot_think(bot, brain):
            room._bot_step(bot, step)
    assert room._open_orders(bot) == 2 * len(room.contracts)
    assert room._bot_think(bot, brain) == []


def test_bot_reactions_are_spread_out(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    room = Room("T", Settings.from_dict({"market": "cards"}), seed=11)
    human = room.add_player("h")
    human.connected = True
    for _ in range(8):
        room.add_bot(human)
    room.start(human)
    first = {}
    real_step = room._bot_step

    def record(p, step):
        first.setdefault(p.id, clock[0] - 1000)
        real_step(p, step)

    monkeypatch.setattr(room, "_bot_step", record)
    while len(first) < 8 and clock[0] < 1060:
        clock[0] += 0.05
        room.tick_bots(clock[0])
    times = sorted(first.values())
    assert len(times) == 8
    assert times[-1] - times[0] > 3  # not one synchronized burst
    assert statistics.pstdev(times) > 1


def test_flow_pressure_sign_and_decay():
    from server.botbrain import flow_pressure
    now = 100_000
    buys = [{"ts": now - 500, "aggr": "buy", "qty": 3}, {"ts": now - 200, "aggr": "buy", "qty": 3}]
    assert flow_pressure(buys, now) > 0.5
    assert flow_pressure([dict(t, aggr="sell") for t in buys], now) < -0.5
    old = [dict(t, ts=t["ts"] - 30_000) for t in buys]
    assert abs(flow_pressure(old, now)) < abs(flow_pressure(buys, now)) / 4
    assert flow_pressure([], now) == 0


def test_buy_flow_pushes_quotes_up():
    m = fermi()
    b = FermiBrain(m, random.Random(3), LEVELS["normal"])
    calm, _ = b.quote_params(None, 0.0)
    pushed, _ = b.quote_params(None, 0.8)
    assert pushed > calm


def test_a_trade_stirs_bots_to_react_soon(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    room = Room("T", Settings.from_dict({"market": "cards"}), seed=4)
    human = room.add_player("h")
    human.connected = True
    for _ in range(6):
        room.add_bot(human)
    room.start(human)
    other = room.add_player("o")
    for pid in room.brains:
        room.bot_next[pid] = clock[0] + 100  # everyone idle for a long time
    room.place_order(other, "sell", 50, 1)
    room.place_order(human, "buy", 50, 1)  # trade prints
    soon = [t for t in room.bot_next.values() if t < clock[0] + 10]
    assert 2 <= len(soon) <= 6


def test_quiet_market_makes_bots_probe_and_tighten(monkeypatch):
    from server.botbrain import restlessness
    assert restlessness(1) == 0 and restlessness(1000) == 1
    clock = [1000.0]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    room = Room("T", Settings.from_dict({"market": "cards", "phases": 1, "phase_seconds": 600}), seed=8)
    human = room.add_player("h")
    human.connected = True
    for _ in range(3):
        room.add_bot(human)
    room.start(human)
    _run(room, clock, 15)
    for pid in room.brains:  # bots have quoted and agree; now nothing happens for a long time
        room.bot_plans.pop(pid, None)
    room.last_trade_at = clock[0]
    before = len(room.trades)
    _run(room, clock, 60)
    assert len(room.trades) > before  # someone got restless and traded


def test_bots_sit_out_custom_questions():
    room = Room("T", Settings.from_dict({"market": "cards"}))
    host = room.add_player("h")
    room.add_bot(host)
    room.update_settings(host, {"market": "fermi", "fermi_mode": "custom", "custom_question": "Q?", "custom_answer": "42"})
    with pytest.raises(GameError):
        room.add_bot(host)
    room.start(host)
    bot = next(p for p in room.players.values() if p.bot)
    assert bot.role == "observer" and not room.brains
    with pytest.raises(GameError):
        room.place_order(bot, "buy", 1, 1)


def test_bot_levels_and_mixed(monkeypatch):
    from server.room import GameError
    room = Room("LV", Settings.from_dict({"market": "cards"}), seed=3)
    h = room.add_player("h")
    for lvl in ("easy", "normal", "hard"):
        room.add_bot(h, lvl)
    room.add_bot(h, "mixed")
    bots = [p for p in room.players.values() if p.bot]
    assert [b.bot_level for b in bots[:3]] == ["easy", "normal", "hard"] and bots[3].bot_level in ("easy", "normal", "hard")
    with pytest.raises(GameError):
        room.add_bot(h, "godlike")
    roster = room.public_snapshot()["players"]
    assert {r["level"] for r in roster if r["bot"]} <= {"easy", "normal", "hard"}
    room.start(h)
    assert {b.level_name for b in room.brains.values()} >= {"easy", "normal", "hard"}


def test_hard_bots_react_fast_and_easy_slow(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    room = Room("RX", Settings.from_dict({"market": "dice"}), seed=5)
    h = room.add_player("h")
    for lvl in ("easy",) * 6 + ("hard",) * 6:
        room.add_bot(h, lvl) if len([p for p in room.players.values() if p.bot]) < 10 else None
    room.start(h)
    delays = {lvl: [room.bot_next[p.id] - clock[0] for p in room.players.values() if p.bot and p.bot_level == lvl]
              for lvl in ("easy", "hard")}
    assert max(delays["hard"]) <= 1.2 * 1.4 + 1e-9  # within about a second (times personal pace)
    assert sum(delays["easy"]) / len(delays["easy"]) > 2 * sum(delays["hard"]) / len(delays["hard"])


def test_hard_bot_takes_a_parity_gap(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    room = Room("AR", Settings.from_dict({"market": "cards", "count": 5, "contracts": ["call", "put"]}), seed=2)
    a, b = room.add_player("a"), room.add_player("b")
    room.add_bot(a, "hard")
    room.start(a)
    bot = next(p for p in room.players.values() if p.bot)
    k = room.contract("call").spec["k"]
    tc, tp = room.contract("call").tick, room.contract("put").tick
    room.place_order(a, "buy", k + 10, 1)  # main bid far above k + call − put
    room.place_order(b, "sell", round(2 / tc) * tc, 1, m="call")
    room.place_order(b, "buy", round(2 / tp) * tp, 1, m="put")
    steps = room._parity_steps(bot)
    assert [(s[1], s[2]) for s in steps] == [("main", "sell"), ("call", "buy"), ("put", "sell")]


def test_tutorial_pause_freezes_the_round(monkeypatch):
    from server import app as appmod
    from server.room import GameError
    clock = [1000.0]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    room = Room("TP", Settings.from_dict(appmod.TUTORIAL_SETTINGS), seed=1)
    h = room.add_player("h")
    h.connected = True
    for _ in range(3):
        room.add_bot(h, "easy")
    room.start(h)
    clock[0] += 10
    room.set_pause(h, True)
    left = room.paused_left
    assert left == pytest.approx(50)
    trades_before = len(room.trades)
    for _ in range(4000):  # 1000 s frozen: no phase change, no bot activity
        clock[0] += 0.25
        room.tick_bots(clock[0])
        room.tick_clock(clock[0])
    assert room.phase == 1 and len(room.trades) == trades_before
    assert room.public_snapshot()["paused_left"] == int(left * 1000)
    room.set_pause(h, False)
    assert room.phase_ends_at - clock[0] == pytest.approx(50)
    normal = Room("NP", Settings.from_dict({"market": "cards"}), seed=1)
    nh = normal.add_player("h")
    normal.start(nh)
    with pytest.raises(GameError):
        normal.set_pause(nh, True)  # only tutorial rooms can pause
