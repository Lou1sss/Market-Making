import random
import time
from dataclasses import asdict

import pytest

from server.room import GameError, Room, Settings


def make_room(n=3, **settings):
    room = Room("TEST", Settings.from_dict({"closing_seconds": 0, **settings}), seed=1)  # step phases exactly
    players = [room.add_player(f"p{i}") for i in range(n)]
    return room, players


def test_host_and_unique_names():
    room = Room("T")
    a, b = room.add_player("Ann"), room.add_player("Ann")
    assert room.host_id == a.id and b.name == "Ann2"


def test_only_host_can_start_and_cannot_trade_in_lobby():
    room, (h, p, _) = make_room()
    with pytest.raises(GameError):
        room.start(p)
    with pytest.raises(GameError):
        room.place_order(h, "buy", 50, 1)
    room.start(h)
    assert room.status == "running" and room.phase == 1


def test_trade_updates_positions_and_settlement_is_zero_sum():
    room, (a, b, c) = make_room(market="cards", count=3)
    room.start(a)
    room.quote(a, {"price": 50, "qty": 5}, {"price": 60, "qty": 5})
    room.place_order(b, "buy", 60, 3)  # lifts a's offer
    room.place_order(c, "sell", 50, 2)  # hits a's bid
    assert (a.position, b.position, c.position) == (-1, 3, -2)
    assert sum(x.cash.get("main", 0) for x in (a, b, c)) == 0
    for _ in range(3):
        room._next_phase()
    assert room.status == "settled"
    assert abs(sum(r["pnl"] for r in room.results)) < 0.05
    main = room.contract("main")
    v = room.market.value
    assert {r["name"]: r["pnl"] for r in room.results}["p1"] == pytest.approx(main.mult * 3 * (v - 60), abs=0.01)


def test_position_limit_counts_open_orders():
    room, (a, b, _) = make_room(max_position=5, max_order_qty=5)
    room.start(a)
    room.place_order(a, "buy", 40, 5)
    with pytest.raises(GameError):
        room.place_order(a, "buy", 39, 1)
    room.place_order(a, "sell", 70, 5)  # short side is independent


def test_quote_replaces_and_rejects_crossed():
    room, (a, *_rest) = make_room()
    room.start(a)
    room.quote(a, {"price": 50, "qty": 1}, {"price": 60, "qty": 1})
    room.quote(a, {"price": 52, "qty": 2}, None)
    main = room.contract("main")
    assert [(o.side, room.px(main, o.price)) for o in room.book.player_orders(a.id)] == [("buy", 52)]
    with pytest.raises(GameError):
        room.quote(a, {"price": 60, "qty": 1}, {"price": 60, "qty": 1})


def test_tick_validation():
    room, (a, *_rest) = make_room()
    room.start(a)
    t = room.contract("main").tick
    room.place_order(a, "buy", 101 * t, 1)
    with pytest.raises(GameError):
        room.place_order(a, "buy", 101 * t + t / 3, 1)
    assert room.book.player_orders(a.id)[0].price == 101  # ticks


def test_defaults_keep_orders_and_private_info_off():
    s = Settings()
    assert not s.private_hints and not s.cancel_on_reveal
    room, (a, b, _c) = make_room(market="cards", count=4)
    room.start(a)
    assert room.private_snapshot(b)["hint"] is None
    room.place_order(a, "buy", 10, 1)
    room._next_phase()
    assert len(room.book.orders) == 1  # resting orders survive a reveal by default


def test_one_reveal_per_phase_last_stays_hidden_and_orders_cancelled():
    room, (a, *_rest) = make_room(market="cards", count=4, cancel_on_reveal=True)
    assert room.settings.phases == 4
    room.start(a)
    room.place_order(a, "buy", 10, 1)
    room._next_phase()
    assert len(room.market.revealed) == 1 and not room.book.orders
    room._next_phase()
    room._next_phase()
    assert len(room.market.revealed) == 3 and room.status == "running"  # last card stays hidden
    room._next_phase()
    assert room.status == "settled"


def test_private_hints_spread_across_players():
    room, players = make_room(n=8, market="dice", count=4, private_hints=True)
    room.start(players[0])
    slots = {room.private_snapshot(p)["hint"]["slot"] for p in players}
    assert slots == {0, 1, 2, 3}


def test_custom_fermi_host_is_moderator_and_answer_hidden():
    room, (h, p, _) = make_room(market="fermi", fermi_mode="custom", custom_question="Q?",
                                custom_answer="123", custom_hints="h1\nh2")
    room.start(h)
    assert h.role == "moderator"
    with pytest.raises(GameError):
        room.place_order(h, "buy", 1, 1)
    pub = room.public_snapshot()
    assert "123" not in str(pub["settings"]) and pub["final"] is None
    assert room.private_snapshot(p)["secret_settings"] is None
    assert room.private_snapshot(h)["hint"]["value"] == 123


def test_fermi_bank_does_not_repeat_until_exhausted():
    room, (h, *_r) = make_room(market="fermi")
    seen = set()
    for _ in range(5):
        room.start(h)
        seen.add(room.market.question)
        while room.status == "running":
            room._next_phase()
        room.back_to_lobby(h)
    assert len(seen) == 5


def test_random_fuzz_conservation():
    rng = random.Random(7)
    room, players = make_room(n=10, max_position=30, max_order_qty=10, phases=3)
    room.start(players[0])
    for _ in range(3000):
        p = rng.choice(players)
        try:
            if rng.random() < 0.1:
                room.cancel_all(p)
            else:
                room.place_order(p, rng.choice(["buy", "sell"]), rng.randint(40, 70), rng.randint(1, 10),
                                 ioc=rng.random() < 0.2)
        except GameError:
            pass
        assert sum(x.position for x in players) == 0
        assert sum(x.cash.get("main", 0) for x in players) == 0
        assert all(abs(x.position) <= 30 for x in players)
        bb, ba = room.book.best("buy"), room.book.best("sell")
        assert bb is None or ba is None or bb < ba


def test_cancel_at_price_range_only_touches_own_side():
    room, (a, b, _) = make_room(tick=0.5)
    room.start(a)
    room.place_order(a, "buy", 50, 1)
    room.place_order(a, "buy", 50.5, 1)
    room.place_order(a, "buy", 52, 1)
    room.place_order(a, "sell", 60, 1)
    room.place_order(b, "buy", 50.5, 1)
    room.cancel_at(a, "buy", 50, 51)
    assert [(o.side, o.price) for o in room.book.player_orders(a.id)] == [("buy", 104), ("sell", 120)]
    assert len(room.book.player_orders(b.id)) == 1


def test_fermi_phases_follow_the_hints():
    assert Settings.from_dict({"market": "fermi", "phases": 9}).phases == 4  # blind phase + 3 hints
    s = Settings.from_dict({"market": "fermi", "fermi_mode": "custom", "custom_hints": "a\n\nb"})
    assert s.phases == 3
    assert Settings.from_dict({"market": "fermi", "fermi_mode": "custom", "custom_hints": ""}).phases == 2
    room, (h, *_r) = make_room(market="fermi")
    room.start(h)
    hints = []
    while room.status == "running":
        room._next_phase()
        hints = room.market.public_state()["hints"] if room.status == "running" else hints
    assert len(hints) == 3  # every phase after the first brings a new hint, none is wasted


def test_bank_hints_narrow_gradually_and_vary():
    from server.questions import QUESTIONS, implied_range
    for q in QUESTIONS:
        a, year = q["answer"], q["unit"] == "" and 1000 < q["answer"] < 2100
        lo, hi = implied_range(q["bounds"])
        assert (lo is None or lo < a) and (hi is None or a < hi)
        assert lo is not None and hi is not None, q["q"]  # by the end both sides are pinned down
        if not year:  # years are linear; the rest by ratio
            assert hi / lo >= 1.1, q["q"]  # the last hint still leaves a range worth trading
            lo1, hi1 = implied_range(q["bounds"][:1])
            assert lo1 is None or hi1 is None or hi1 / lo1 >= 2, q["q"]  # the first hint is never precise
        between = sum(h.startswith("Between") for h in q["hints"])
        assert between <= 1, q["q"]  # not just a list of "between A and B"


def test_average_entry_price():
    room, (a, b, _c) = make_room(market="dice", count=4, max_position=50)
    room.start(a)
    room.place_order(b, "sell", 10, 2); room.place_order(a, "buy", 10, 2)
    room.place_order(b, "sell", 13, 1); room.place_order(a, "buy", 13, 1)
    assert room.private_snapshot(a)["avg"]["main"] == 11  # (10·2 + 13) / 3
    assert room.private_snapshot(b)["avg"]["main"] == 11  # short at the same average
    room.place_order(b, "buy", 20, 1); room.place_order(a, "sell", 20, 1)
    assert a.pos["main"] == 2 and room.private_snapshot(a)["avg"]["main"] == 11  # reducing keeps the average
    room.place_order(b, "buy", 15, 5); room.place_order(a, "sell", 15, 5)
    assert a.pos["main"] == -3 and room.private_snapshot(a)["avg"]["main"] == 15  # flipped: starts over
    room.place_order(b, "sell", 9, 3); room.place_order(a, "buy", 9, 3)
    assert a.pos["main"] == 0 and "main" not in room.private_snapshot(a)["avg"]


def test_new_host_mid_custom_round_does_not_see_the_answer():
    room, (h, p, _q) = make_room(market="fermi", fermi_mode="custom", custom_question="Q?",
                                 custom_answer="4242", custom_hints="h1")
    room.start(h)
    h.connected, p.connected = False, True
    h.last_seen -= 60
    room.housekeeping(time.time())
    assert room.host_id == p.id
    assert "4242" not in str(room.private_snapshot(p))  # p is still trading this round


def test_garbage_settings_and_quotes_are_rejected_cleanly():
    bad = [None, [], {}, {"a": 1}, [1], float("inf"), float("nan"), -5, "x" * 5000, True]
    for k in asdict(Settings()):
        for v in bad:
            Settings.from_dict({k: v})  # never raises
    room, (a, *_r) = make_room()
    room.start(a)
    for leg in ("x", 5, [1, 2]):
        with pytest.raises(GameError):
            room.quote(a, leg, None)
    with pytest.raises(GameError):
        room.place_order(a, "buy", 10, float("inf"))
    room.cancel_at(a, "buy", 1, 2, m=["main"])  # ignored
