"""Fuzz the live websocket with malformed messages: python tools/fuzz_ws.py [ws://localhost:8000/ws]"""
import asyncio, json, random, websockets
import sys
URL = sys.argv[1] if len(sys.argv) > 1 else "ws://localhost:8000/ws"
VALS = [None, 1, -1, 0, 1.5, "1e999", "NaN", "abc", [], {}, [1], {"price": 5, "qty": 1}, "main", "x" * 300, True]
TYPES = ["order", "quote", "cancel", "cancel_at", "cancel_all", "settings", "start", "advance", "lobby", "add_bot", "kick", "ping", "nope", None, 5]
KEYS = ["side", "price", "qty", "m", "bid", "ask", "id", "lo", "hi", "settings", "player_id", "ioc", "code", "token", "name"]

async def main():
    rng = random.Random(1)
    async with websockets.connect(URL) as ws:
        await ws.send(json.dumps({"t": "create", "name": "fuzz"}))
        joined = None
        while not joined:
            m = json.loads(await ws.recv())
            if m["t"] == "joined": joined = m
        await ws.send(json.dumps({"t": "add_bot"}))
        await ws.send(json.dumps({"t": "start"}))
        raw = ["", "[]", "null", "{", "NaN", '{"t": Infinity}', '{"t":"order","qty":Infinity,"price":1,"side":"buy"}',
               '{"t":"order","qty":1,"price":NaN,"side":"buy"}', '{"t":"settings","settings":{"count":Infinity}}']
        errors, sent = 0, 0
        seen = {"pong": False, "errors": 0, "fatal": None}
        async def reader():
            async for raw_msg in ws:
                m = json.loads(raw_msg)
                if m["t"] == "pong": seen["pong"] = True
                if m["t"] == "error":
                    seen["errors"] += 1
                    if m.get("fatal"): seen["fatal"] = m
        rt = asyncio.create_task(reader())
        for i in range(1500):
            if i < len(raw): text = raw[i]
            else:
                msg = {"t": rng.choice(TYPES)}
                for k in rng.sample(KEYS, rng.randint(0, 5)): msg[k] = rng.choice(VALS)
                if msg["t"] == "settings" and rng.random() < 0.5:
                    msg["settings"] = {rng.choice(["market", "count", "contracts", "bot_speed", "event_rate", "tick"]): rng.choice(VALS)}
                text = json.dumps(msg)
            await ws.send(text); sent += 1
            if i % 20 == 0: await asyncio.sleep(1.0)  # stay under the rate limit
        await asyncio.sleep(0.5)
        # connection still usable?
        seen["pong"] = False
        await ws.send(json.dumps({"t": "ping"}))
        await asyncio.sleep(1.5)
        print("sent", sent, "connection alive:", seen["pong"], "errors returned:", seen["errors"], "fatal:", seen["fatal"])
        rt.cancel()

asyncio.run(main())
