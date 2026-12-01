import random

import pytest

from server.room import GameError, Room, Settings


def make_room(n=3, **settings):
    room = Room("TEST", Settings.from_dict(settings), seed=1)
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
    room, (a, b, c) = make_room(market="cards", count=8, phases=2)
    room.start(a)
    room.quote(a, {"price": 50, "qty": 5}, {"price": 60, "qty": 5})
    room.place_order(b, "buy", 60, 3)  # lifts a's offer
    room.place_order(c, "sell", 50, 2)  # hits a's bid
    assert (a.position, b.position, c.position) == (-1, 3, -2)
    assert a.cash_ticks + b.cash_ticks + c.cash_ticks == 0
    room._next_phase()
    room._next_phase()
    assert room.status == "settled"
    assert abs(sum(r["pnl"] for r in room.results)) < 1e-9
    v = room.market.value
    assert {r["name"]: r["pnl"] for r in room.results}["p1"] == 3 * (v - 60)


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
    assert [(o.side, o.price) for o in room.book.player_orders(a.id)] == [("buy", 52)]
    with pytest.raises(GameError):
        room.quote(a, {"price": 60, "qty": 1}, {"price": 60, "qty": 1})


def test_tick_validation():
    room, (a, *_rest) = make_room(tick=0.5)
    room.start(a)
    room.place_order(a, "buy", 50.5, 1)
    with pytest.raises(GameError):
        room.place_order(a, "buy", 50.3, 1)
    assert room.book.player_orders(a.id)[0].price == 101  # ticks


def test_reveals_keep_one_hidden_and_cancel_orders():
    room, (a, *_rest) = make_room(market="cards", count=4, phases=5, reveal_per_phase=2)
    room.start(a)
    room.place_order(a, "buy", 10, 1)
    room._next_phase()
    assert len(room.market.revealed) == 2 and not room.book.orders
    room._next_phase()
    room._next_phase()
    assert len(room.market.revealed) == 3  # last card stays hidden until settlement


def test_private_hints_spread_across_players():
    room, players = make_room(n=8, market="dice", count=4)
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
    room, (h, *_r) = make_room(market="fermi", phases=1)
    seen = set()
    for _ in range(5):
        room.start(h)
        seen.add(room.market.question)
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
        assert sum(x.cash_ticks for x in players) == 0
        assert all(abs(x.position) <= 30 for x in players)
        bb, ba = room.book.best("buy"), room.book.best("sell")
        assert bb is None or ba is None or bb < ba
