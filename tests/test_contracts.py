import random
import time

import pytest

from server import contracts as ct
from server.room import GameError, Room, Settings


def room_with(n_players=3, **settings):
    room = Room("C", Settings.from_dict({"closing_seconds": 0, **settings}), seed=7)  # step phases exactly
    players = [room.add_player(f"p{i}") for i in range(n_players)]
    return room, players


def test_catalog_depends_on_count():
    ok = lambda market, n: {c["key"] for c in ct.catalog(market, n) if c["ok"]}
    assert "product" in ok("dice", 5) and "product3" not in ok("dice", 5)
    assert "product3" in ok("dice", 6) and "product" not in ok("dice", 6)
    assert "max" in ok("dice", 4) and "max" not in ok("dice", 5)
    assert "pairs" in ok("cards", 5) and "pairs" not in ok("cards", 4)
    assert {"call", "put"}.isdisjoint(ok("fermi", 5))


def test_settings_validate_contracts_and_force_phases():
    s = Settings.from_dict({"market": "dice", "count": 7, "contracts": ["product", "product3", "call", "nope"]})
    assert s.contracts == ["product3", "call"] and s.phases == 7
    s2 = Settings.from_dict({"market": "fermi"}, s)
    assert s2.contracts == []  # switching underlying resets to its default: no sub-markets
    assert Settings.from_dict({"market": "cards", "count": 20}).count == 8
    many = Settings.from_dict({"market": "cards", "contracts": ["hearts", "red", "face", "spread", "pairs", "call"]})
    assert len(many.contracts) == ct.MAX_EXTRA


@pytest.mark.parametrize("market,extra", [
    ("dice", ["product", "spread", "top", "call", "binary"]),
    ("cards", ["hearts", "pairs", "straddle", "band", "put"]),
    ("events", ["call", "put", "straddle", "binary", "band"]),
])
def test_every_contract_carries_about_ten_points_of_risk(market, extra):
    room, (h, *_r) = room_with(market=market, contracts=extra)
    room.start(h)
    assert room.contracts[0].id == "main" and {c.id for c in room.contracts[1:]} == set(extra)
    for c in room.contracts:
        assert c.mult * c.sd == pytest.approx(10, rel=1e-9)
        assert c.tick > 0
        if c.bounded:
            assert c.tick == 1 and 0 < c.mean < 100
    if market == "dice":
        assert room.contract("product").tail and not room.contract("main").tail


def test_options_settle_on_the_main_value():
    room, (a, b, _c) = room_with(market="dice", count=5, contracts=["call", "put", "straddle", "binary", "band"])
    room.start(a)
    for _ in range(5):
        room._next_phase()
    s = sum(it["value"] for it in room.market.items)
    k = room.contract("call").name.split()[-1]
    k = float(k)
    v = room.values
    assert v["main"] == s
    assert v["call"] == max(s - k, 0) and v["put"] == max(k - s, 0) and v["straddle"] == abs(s - k)
    assert v["call"] - v["put"] == pytest.approx(s - k)  # put-call parity
    assert v["binary"] in (0, 100)


def test_points_pnl_uses_each_markets_multiplier():
    room, (a, b, _c) = room_with(market="cards", count=3, contracts=["binary"])
    room.start(a)
    main, binary = room.contract("main"), room.contract("binary")
    room.place_order(a, "sell", 20, 2)
    room.place_order(b, "buy", 20, 2)
    room.place_order(a, "sell", 40, 1, m="binary")
    room.place_order(b, "buy", 40, 1, m="binary")
    for _ in range(3):
        room._next_phase()
    r = {x["name"]: x for x in room.results}
    expect_b = main.mult * 2 * (room.values["main"] - 20) + binary.mult * (room.values["binary"] - 40)
    assert r["p1"]["pnl"] == pytest.approx(expect_b, abs=0.02)
    assert set(r["p1"]["by_market"]) == {"main", "binary"}
    assert r["p0"]["pnl"] == pytest.approx(-r["p1"]["pnl"], abs=0.02)


def test_limits_and_cancels_are_per_market():
    room, (a, b, _c) = room_with(market="dice", max_position=5, contracts=["binary"])
    room.start(a)
    room.place_order(a, "buy", 10, 5)
    with pytest.raises(GameError):
        room.place_order(a, "buy", 9, 1)
    room.place_order(a, "buy", 30, 5, m="binary")  # separate limit
    room.cancel_all(a, "binary")
    assert room._open_orders(a) == 1
    with pytest.raises(GameError):
        room.place_order(a, "buy", 1, 1, m="nope")


def test_estimation_options_list_at_phase_two_from_the_mid(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    room, (a, b, _c) = room_with(market="fermi", contracts=["binary", "straddle", "band"], tick=1,
                            cancel_on_reveal=True)
    room.start(a)
    assert room.contract("main").mult is None and not room.contract("binary").listed
    with pytest.raises(GameError):
        room.place_order(a, "buy", 10, 1, m="binary")
    room.place_order(a, "buy", 900, 1)
    room.place_order(b, "sell", 1100, 1)
    room._next_phase()
    main, binary = room.contract("main"), room.contract("binary")
    assert main.mult == pytest.approx(10 / 995)  # geometric mid of 900 / 1100, 3 significant digits
    assert binary.listed and binary.name == "Binary >995" and binary.mean == pytest.approx(50, abs=3)
    room.place_order(a, "buy", 40, 1, m="binary")
    assert room._open_orders(a) == 1 + 0  # main bid was cancelled by the hint reveal; binary bid rests


def test_estimation_without_any_quotes_settles_with_fallback_multiplier():
    room, (a, b, _c) = room_with(market="fermi", contracts=["binary"])
    room.start(a)
    for _ in range(room.settings.phases):
        room._next_phase()
    assert room.status == "settled" and room.contract("main").mult == pytest.approx(10 / room.market.value)
    assert "binary" not in room.values  # never listed


def test_multi_market_fuzz_conservation():
    rng = random.Random(3)
    room, players = room_with(n_players=8, market="dice", contracts=["call", "binary", "top"], max_position=15)
    room.start(players[0])
    ids = [c.id for c in room.contracts]
    for _ in range(3000):
        p, m = rng.choice(players), rng.choice(ids)
        c = room.contract(m)
        try:
            if rng.random() < 0.1:
                room.cancel_all(p, m)
            else:
                ticks = rng.randint(0, int((100 if c.bounded else c.mean * 2 + 1) / c.tick))
                room.place_order(p, rng.choice(["buy", "sell"]), ticks * c.tick, rng.randint(1, 5),
                                 ioc=rng.random() < 0.2, m=m)
        except GameError:
            pass
    for m in ids:
        assert sum(p.pos.get(m, 0) for p in players) == 0
        assert sum(p.cash.get(m, 0) for p in players) == 0
        assert all(abs(p.pos.get(m, 0)) <= 15 for p in players)


def test_bots_trade_several_markets(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    room, (h, *_r) = room_with(n_players=1, market="dice", contracts=["call", "put", "binary"])
    h.connected = True
    for _ in range(6):
        room.add_bot(h)
    room.start(h)
    while room.status == "running":
        clock[0] += 0.25
        room.tick_bots(clock[0])
        room.tick_clock(clock[0])
    traded = {t["m"] for t in room.trades}
    assert len(traded) >= 3
