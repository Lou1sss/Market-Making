"""Post-round review data: recorded during the round, sent only after settlement."""
import time

import pytest

from server import app as appmod
from server.room import Room, Settings


def make_room(n=3, seed=4, **settings):
    room = Room("R", Settings.from_dict({"closing_seconds": 0, **settings}), seed=seed)
    return room, [room.add_player(f"p{i}") for i in range(n)]


def test_fair_at_the_time_uses_public_cards_only():
    room, (a, b, _c) = make_room(market="cards", count=4, private_hints=True)
    room.start(a)
    room._next_phase()  # one card public
    m = room.market
    shown = sum(m.items[i]["value"] for i in m.revealed)
    room.place_order(b, "sell", 30, 1)
    room.place_order(a, "buy", 30, 1)
    fill = room.round_fills[a.id][0]
    # 3 unknown cards from the 51 left: mean value of the remaining deck
    rest = [v for v in range(1, 14) for _ in range(4)]
    for i in m.revealed:
        rest.remove(m.items[i]["value"])
    exact = shown + 3 * sum(rest) / len(rest)
    assert fill["fair_kind"] == "fair" and fill["fair"] == pytest.approx(exact, abs=0.6)
    assert room.private_snapshot(a)["review"] is None  # nothing before settlement
    while room.status == "running":
        room._next_phase()
    rv = room.private_snapshot(a)["review"]
    main = room.contract("main")
    assert rv["fills"][0]["edge"] == pytest.approx(main.mult * (fill["fair"] - 30), abs=0.002)
    assert rv["edge"] + rv["luck"] == pytest.approx(next(r["pnl"] for r in room.results if r["id"] == a.id), abs=0.02)
    assert room.private_snapshot(b)["review"]["fills"][0]["side"] == "sell"


def test_estimation_falls_back_to_the_mid():
    room, (a, b, _c) = make_room(market="fermi", tick=1)
    room.start(a)
    room.place_order(b, "sell", 120, 2)
    room.place_order(b, "buy", 80, 1)
    room.place_order(a, "buy", 120, 1)
    f = room.round_fills[a.id][0]
    assert f["fair_kind"] == "mid" and f["fair"] == pytest.approx(100)


def test_markout_ten_seconds_after_a_passive_fill(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    room, (a, b, c) = make_room(market="dice", count=5, phase_seconds=60)
    room.start(a)
    room.place_order(a, "sell", 20, 1)  # a rests an offer
    room.place_order(b, "buy", 20, 1)  # b lifts it: a is the passive side
    room.place_order(c, "buy", 25, 1)
    room.place_order(c, "sell", 27, 1)  # the mid moves to 26
    clock[0] += 9
    room.tick_clock(clock[0])
    assert room.round_fills[a.id][0]["markout"] is None
    clock[0] += 2
    room.tick_clock(clock[0])
    assert room.round_fills[a.id][0]["markout"] == pytest.approx(-(26 - 20))  # sold at 20, mid went to 26
    assert room.round_fills[b.id][0]["markout"] is None  # aggressive fills are not marked out


def test_parity_gap_is_recorded(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    room, (a, b, _c) = make_room(market="cards", count=5, contracts=["call", "put"])
    room.start(a)
    k = room.contract("call").spec["k"]
    # main bid well above k + (call ask − put bid): sell main, buy call, sell put
    room.place_order(a, "buy", k + 10, 1)
    tc, tp = room.contract("call").tick, room.contract("put").tick
    room.place_order(b, "sell", round(2 / tc) * tc, 1, m="call")
    room.place_order(b, "buy", round(2 / tp) * tp, 1, m="put")
    clock[0] += 1
    room.tick_clock(clock[0])
    assert room.arbs and room.arbs[0]["dir"] == "sell_main" and room.arbs[0]["gap"] > 5
    assert room.public_snapshot()["arbs"] is None  # only after settlement
    while room.status == "running":
        room._next_phase()
    assert room.public_snapshot()["arbs"]


def test_tutorial_room_settings_and_bots():
    s = Settings.from_dict(appmod.TUTORIAL_SETTINGS)
    assert s.tutorial and s.market == "cards" and s.count == 5 and s.phase_seconds == 60
    assert s.bot_speed == "slow" and s.contracts == [] and not s.private_hints
    assert not Settings().tutorial


@pytest.mark.parametrize("extra", [["call", "put", "straddle", "binary", "spread"], ["band", "spread"]])
def test_contract_specs_drive_the_risk_chart(extra):
    room, (a, *_r) = make_room(market="dice", contracts=extra)
    room.start(a)
    specs = {c.id: c.spec for c in room.contracts}
    assert specs["main"] == {"type": "main"} and specs["spread"] == {"type": "stat"}
    if "call" in specs:
        assert specs["call"]["k"] == specs["put"]["k"] == specs["straddle"]["k"] and "k" in specs["binary"]
    if "band" in specs:
        assert specs["band"]["lo"] < specs["band"]["hi"]
    for c in room.contracts[1:]:
        if c.spec["type"] in ("call", "put", "straddle", "binary", "band"):
            for x in (10.0, 17.5, 25.0):
                sp = c.spec
                want = {"call": max(x - sp.get("k", 0), 0), "put": max(sp.get("k", 0) - x, 0),
                        "straddle": abs(x - sp.get("k", 0)), "binary": 100.0 if x > sp.get("k", 0) else 0.0,
                        "band": 100.0 if sp.get("lo", 0) < x < sp.get("hi", 0) else 0.0}[sp["type"]]
                assert c.payoff([{"value": x}]) == pytest.approx(want)
