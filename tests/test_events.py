import random
import time

import pytest

from server.events import BASE, EventMarket, simulate_final
from server.room import Room, Settings


def test_every_phase_has_news_and_the_value_follows_the_effects():
    m = EventMarket(random.Random(1), 8, "mid", 45)
    assert len(m.batches) == 8 and all(1 <= len(b) <= 2 for b in m.batches)
    v = BASE
    for it in m.items:
        v = it.apply(v)
        assert 0 <= v <= 100 and 0 < it.at < 45
    assert m.value == pytest.approx(round(v, 1))
    kinds = {it.kind for s in range(40) for it in EventMarket(random.Random(s), 8).items}
    assert kinds == {"add", "mult", "gamble", "rumour"}


def test_news_pops_with_an_estimate_and_resolves_at_phase_end():
    m = EventMarket(random.Random(3), 4, "high", 45)
    first = m.batches[0][0]
    assert m.due(1, first.at - 0.1) == []
    out = m.due(1, first.at)
    assert out == [first]
    v = first.view()
    assert not v["resolved"] and "result" not in v and v["estimate"]
    rev = m.reveal_next()  # phase 1 ends
    assert all(i["resolved"] and "result" in i for i in rev["items"])
    assert rev["late"] == [it.id for it in m.batches[0][1:]]  # the rest came out at once
    state = m.public_state()
    assert "value" not in state and all("before" not in i and "after" not in i for i in state["news"])


def test_bot_simulation_matches_the_real_distribution():
    real = sorted(EventMarket(random.Random(s), 8, "mid").value for s in range(1500))
    m, rng = EventMarket(random.Random(99), 8, "mid"), random.Random(9)
    sim = sorted(simulate_final(m, rng) for _ in range(1500))
    assert abs(sum(real) / 1500 - sum(sim) / 1500) < 2.5
    assert abs(real[750] - sim[750]) < 4
    for _ in range(8):
        m.reveal_next()
    assert {simulate_final(m, rng) for _ in range(20)} == {m.value}  # everything resolved: no doubt left


def run_room(monkeypatch, settings, wait_each):
    clock = [1000.0]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    room = Room("E", Settings.from_dict(settings), seed=6)
    h = room.add_player("h")
    room.start(h)
    while room.status == "running" and not room.closing:
        for _ in range(int((wait_each or 1e9) * 4)):
            clock[0] += 0.25
            room.tick_clock(clock[0])
            if room.status != "running" or room.closing:
                break
        else:
            room.advance(h)  # the host skips ahead
    return room, h, clock


def test_events_round_shows_every_item_and_never_the_value(monkeypatch):
    for wait in (1, None):  # skipping fast, or letting every phase run out
        room, h, clock = run_room(monkeypatch, {"market": "events"}, wait)
        assert room.settings.phases == 8 and room.settings.contracts == [] and room.closing
        news = [m for _, m in room.events if m.get("kind") == "news"]
        resolved = [i for _, m in room.events if m.get("kind") in ("phase", "closing") and m.get("reveal")
                    for i in m["reveal"]["items"]]
        assert len(resolved) == len(room.market.items)  # every effect announced before the closing period
        assert all(i["resolved"] for i in resolved)
        if wait is None:
            assert len(news) == len(room.market.items)  # with time, each item popped up first
        snap = str(room.public_snapshot()["reveal"])
        assert "'value'" not in snap and "before" not in snap


def test_closing_period_for_every_market(monkeypatch):
    for market in ("cards", "dice", "fermi", "events"):
        room, h, clock = run_room(monkeypatch, {"market": market, "closing_seconds": 20, "phase_seconds": 10}, None)
        assert room.closing and room.status == "running"
        assert any(m.get("kind") == "closing" for _, m in room.events)
        clock[0] += 19
        room.tick_clock(clock[0])
        assert room.status == "running"  # still digesting
        clock[0] += 2
        room.tick_clock(clock[0])
        assert room.status == "settled" and not room.closing


def test_no_closing_period_when_set_to_zero(monkeypatch):
    room, h, clock = run_room(monkeypatch, {"market": "cards", "closing_seconds": 0}, 1)
    assert room.status == "settled"


@pytest.mark.parametrize("market,extra", [
    ("cards", {}), ("dice", {"count": 8}), ("fermi", {}), ("events", {}),
    ("fermi", {"fermi_mode": "custom", "custom_question": "Q", "custom_answer": "5", "custom_hints": "a\nb"}),
])
def test_closing_starts_with_everything_revealed(market, extra, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    room = Room("X", Settings.from_dict({"market": market, **extra}), seed=2)
    h = room.add_player("h")
    room.start(h)
    while not room.closing:
        assert room.status == "running"
        room.advance(h)
    st, m = room.market.public_state(), room.market
    if market in ("cards", "dice"):
        assert len(st["revealed"]) == m.count and sum(i["value"] for i in st["revealed"]) == m.value
        closing = next(e for _, e in room.events if e.get("kind") == "closing")
        assert closing["reveal"]["type"] == "items"  # the last card / die comes out with the closing call
    elif market == "fermi":
        assert len(st["hints"]) == len(m.hints)
    else:
        assert all(i["resolved"] for i in st["news"]) and len(st["news"]) == len(m.items)
    room.advance(h)
    assert room.status == "settled"
