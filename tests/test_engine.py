from server.engine import BUY, SELL, OrderBook


def test_rest_and_levels():
    b = OrderBook()
    b.submit("a", BUY, 50, 3)
    b.submit("b", BUY, 51, 2)
    b.submit("c", SELL, 55, 4)
    assert b.best(BUY) == 51 and b.best(SELL) == 55
    assert b.levels(BUY) == [(51, 2, 1), (50, 3, 1)]
    assert b.levels(SELL) == [(55, 4, 1)]


def test_price_time_priority_and_partial_fill():
    b = OrderBook()
    b.submit("a", SELL, 55, 2)
    b.submit("b", SELL, 55, 3)
    b.submit("c", SELL, 54, 1)
    r = b.submit("x", BUY, 55, 4)
    # best price first (54), then time priority at 55 (a before b)
    assert [(f.price, f.qty, f.seller_id) for f in r.fills] == [(54, 1, "c"), (55, 2, "a"), (55, 1, "b")]
    assert r.order is None
    assert b.levels(SELL) == [(55, 2, 1)]


def test_trade_at_resting_price_and_remainder_rests():
    b = OrderBook()
    b.submit("a", BUY, 50, 2)
    r = b.submit("x", SELL, 48, 5)
    assert [(f.price, f.qty) for f in r.fills] == [(50, 2)]
    assert r.order is not None and r.order.remaining == 3 and r.order.price == 48
    assert b.best(SELL) == 48 and b.best(BUY) is None


def test_ioc_does_not_rest():
    b = OrderBook()
    b.submit("a", SELL, 55, 1)
    r = b.submit("x", BUY, 56, 3, ioc=True)
    assert r.filled_qty == 1 and r.order is None
    assert not b.orders


def test_self_trade_prevention_cancels_resting():
    b = OrderBook()
    b.submit("x", SELL, 55, 2)
    b.submit("a", SELL, 56, 2)
    r = b.submit("x", BUY, 56, 2)
    assert [o.player_id for o in r.self_cancelled] == ["x"]
    assert [(f.price, f.seller_id) for f in r.fills] == [(56, "a")]
    assert not b.player_orders("x")


def test_cancel_and_cancel_player():
    b = OrderBook()
    o1 = b.submit("a", BUY, 50, 1).order
    b.submit("a", SELL, 60, 1)
    b.submit("b", BUY, 50, 1)
    assert b.cancel(o1.id).id == o1.id
    assert b.levels(BUY) == [(50, 1, 1)]
    assert len(b.cancel_player("a")) == 1
    assert b.best(SELL) is None
    assert b.cancel(9999) is None
