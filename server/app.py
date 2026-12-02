"""HTTP + WebSocket server.

One process holds every room in memory. A background loop (every 50 ms) advances phase
timers, flushes room events and pushes state to clients. Each connection has its own
writer task; state messages are coalesced so a slow client only ever gets the latest
state instead of an ever-growing backlog.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import secrets
import time
from collections import deque
from pathlib import Path

from starlette.applications import Starlette
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles
from starlette.websockets import WebSocket, WebSocketDisconnect

from .room import GameError, Player, Room, Settings

STATIC = Path(__file__).resolve().parent.parent / "static"
LOOP_INTERVAL = 0.05
STATE_INTERVAL = 0.1  # max 10 state pushes per second per room
MAX_ROOMS = 500
MAX_MSG_BYTES = 8192
RATE_PER_SEC = 25  # sustained messages per second per connection
RATE_BURST = 50
EMPTY_ROOM_TTL = 30 * 60
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ"
TUTORIAL_SETTINGS = {"tutorial": True, "market": "cards", "count": 5, "phase_seconds": 60, "closing_seconds": 20,
                     "bot_speed": "slow", "contracts": [], "private_hints": False, "cancel_on_reveal": False}

rooms: dict[str, Room] = {}
conns: dict[str, dict[str, "Conn"]] = {}  # room code -> player id -> live connection
pub_cache: dict[str, tuple[str, str]] = {}  # room code -> (public snapshot JSON, roster JSON)
last_push: dict[str, float] = {}


class Conn:
    def __init__(self, ws: WebSocket):
        self.ws = ws
        self.room: Room | None = None
        self.player: Player | None = None
        self.queue: deque[str] = deque()
        self.state_pending = False
        self.wake = asyncio.Event()
        self.closed = False
        self.trade_cursor = 0
        self.trade_view: tuple | None = None
        self.roster_sent: str | None = None
        self._tokens = float(RATE_BURST)
        self._t = time.monotonic()

    def allow(self) -> bool:
        now = time.monotonic()
        self._tokens = min(RATE_BURST, self._tokens + (now - self._t) * RATE_PER_SEC)
        self._t = now
        if self._tokens < 1:
            return False
        self._tokens -= 1
        return True

    def send(self, msg: dict) -> None:
        if len(self.queue) > 500:  # client is hopelessly behind
            self.closed = True
        self.queue.append(json.dumps(msg, ensure_ascii=False))
        self.wake.set()

    def mark_state(self) -> None:
        self.state_pending = True
        self.wake.set()

    def build_state(self) -> str:
        room, p = self.room, self.player
        assert room and p
        view = (room.round, room.status == "settled" or room.settings.show_counterparties)
        reset = view != self.trade_view
        if reset:
            self.trade_view, self.trade_cursor = view, 0
        new = [room.public_trade(t) for t in room.trades[self.trade_cursor:]]
        self.trade_cursor = len(room.trades)
        pub, roster = pub_cache.get(room.code) or snapshot_json(room)
        rest = json.dumps({"me": room.private_snapshot(p), "trades": new, "trades_reset": reset},
                          ensure_ascii=False)
        out = '{"t":"state","pub":' + pub + "," + rest[1:-1]
        if roster is not self.roster_sent:  # the player list only goes out when it changed
            self.roster_sent = roster
            out += ',"roster":' + roster
        return out + "}"


def snapshot_json(room: Room) -> tuple[str, str]:
    snap = room.public_snapshot()
    roster = json.dumps(snap.pop("players"), ensure_ascii=False)
    prev = pub_cache.get(room.code)
    if prev and prev[1] == roster:
        roster = prev[1]  # keep identity so connections can tell it is unchanged
    return json.dumps(snap, ensure_ascii=False), roster


async def writer(conn: Conn) -> None:
    try:
        while not conn.closed:
            await conn.wake.wait()
            conn.wake.clear()
            while conn.queue:
                await conn.ws.send_text(conn.queue.popleft())
            if conn.state_pending and conn.room and conn.player:
                conn.state_pending = False
                await conn.ws.send_text(conn.build_state())
    except Exception:
        conn.closed = True
    if conn.closed:
        with contextlib.suppress(Exception):
            await conn.ws.close()


def new_code() -> str:
    while True:
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(4))
        if code not in rooms:
            return code


def bind(conn: Conn, room: Room, player: Player) -> None:
    old = conns.setdefault(room.code, {}).get(player.id)
    if old is not None and old is not conn:
        old.send({"t": "error", "msg": "You opened this room in another window", "fatal": True})
        old.closed = True
        old.wake.set()
    conns[room.code][player.id] = conn
    conn.room, conn.player = room, player
    conn.trade_view = None
    conn.roster_sent = None
    room.set_connected(player, True)
    conn.send({"t": "joined", "code": room.code, "player_id": player.id, "token": player.token,
               "name": player.name})
    conn.mark_state()


def handle(conn: Conn, msg: dict) -> None:
    t = msg.get("t")
    if t == "ping":
        conn.send({"t": "pong", "now": int(time.time() * 1000)})
        return
    if t == "create":
        if len(rooms) >= MAX_ROOMS:
            raise GameError("The server is full. Please try again later")
        settings = Settings.from_dict(msg.get("settings") or {})
        if settings.tutorial:  # guided practice: a gentle card round against three slow bots
            settings = Settings.from_dict(TUTORIAL_SETTINGS)
        room = Room(new_code(), settings)
        rooms[room.code] = room
        host = room.add_player(msg.get("name", ""))
        if settings.tutorial:
            for _ in range(3):
                room.add_bot(host, "easy")  # the tutorial plays against easy bots
        bind(conn, room, host)
        return
    if t == "join":
        room = rooms.get(str(msg.get("code", "")).strip().upper())
        if room is None:
            raise GameError("That room does not exist or has closed")
        player = room.player_by_token(msg["token"]) if msg.get("token") else None
        bind(conn, room, player or room.add_player(msg.get("name", "")))
        return

    room, p = conn.room, conn.player
    if room is None or p is None or room.players.get(p.id) is not p:
        raise GameError("Join a room first")
    if t == "order":
        room.place_order(p, msg.get("side"), msg.get("price"), msg.get("qty"), bool(msg.get("ioc")),
                         m=str(msg.get("m") or "main"))
    elif t == "quote":
        room.quote(p, msg.get("bid"), msg.get("ask"), m=str(msg.get("m") or "main"))
    elif t == "cancel":
        room.cancel(p, msg.get("id"))
    elif t == "cancel_at":
        room.cancel_at(p, msg.get("side"), msg.get("lo"), msg.get("hi"), m=str(msg.get("m") or "main"))
    elif t == "cancel_all":
        room.cancel_all(p, str(msg.get("m")) if msg.get("m") else None)
    elif t == "settings":
        room.update_settings(p, msg.get("settings") or {})
    elif t == "start":
        room.start(p)
    elif t == "advance":
        room.advance(p)
    elif t == "lobby":
        room.back_to_lobby(p)
    elif t == "add_bot":
        room.add_bot(p, str(msg.get("level") or "normal"))
    elif t == "pause":
        room.set_pause(p, bool(msg.get("on")))
    elif t == "kick":
        room.remove_player(p, str(msg.get("player_id", "")))
    else:
        raise GameError("Unknown command")


async def ws_endpoint(ws: WebSocket) -> None:
    await ws.accept()
    conn = Conn(ws)
    task = asyncio.create_task(writer(conn))
    try:
        while not conn.closed:
            text = await ws.receive_text()
            if len(text) > MAX_MSG_BYTES:
                conn.send({"t": "error", "msg": "Message too large"})
                continue
            if not conn.allow():
                conn.send({"t": "error", "msg": "Too many actions. Slow down a little"})
                continue
            try:
                msg = json.loads(text)
                if not isinstance(msg, dict):
                    raise ValueError
            except ValueError:
                conn.send({"t": "error", "msg": "Malformed message"})
                continue
            try:
                handle(conn, msg)
            except GameError as e:
                conn.send({"t": "error", "msg": str(e), "ref": msg.get("t")})
            except Exception as e:  # a malformed message must not end the connection
                print(f"[ws] bad message {text[:200]!r}: {e!r}")
                conn.send({"t": "error", "msg": "Malformed message", "ref": msg.get("t")})
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        conn.closed = True
        conn.wake.set()
        room, p = conn.room, conn.player
        if room and p and conns.get(room.code, {}).get(p.id) is conn:
            del conns[room.code][p.id]
            room.set_connected(p, False)
        with contextlib.suppress(Exception):
            await task


async def game_loop() -> None:
    last_housekeeping = 0.0
    while True:
        await asyncio.sleep(LOOP_INTERVAL)
        now = time.time()
        do_housekeeping = now - last_housekeeping > 1
        if do_housekeeping:
            last_housekeeping = now
        for code, room in list(rooms.items()):
            try:
                room.tick_clock(now)
                room.tick_bots(now)
                if do_housekeeping:
                    room.housekeeping(now)
                    if room.connected_count == 0:
                        idle_since = max((p.last_seen for p in room.players.values()), default=room.created)
                        if now - idle_since > EMPTY_ROOM_TTL:
                            rooms.pop(code, None)
                            conns.pop(code, None)
                            pub_cache.pop(code, None)
                            last_push.pop(code, None)
                            continue
                room_conns = conns.get(code, {})
                events, room.events = room.events, []
                for target, msg in events:
                    if target is None:
                        for c in room_conns.values():
                            c.send(msg)
                    elif target in room_conns:
                        c = room_conns[target]
                        c.send(msg)
                        if msg.get("t") == "kicked":
                            c.closed = True
                if room.dirty and now - last_push.get(code, 0) >= STATE_INTERVAL:
                    room.dirty = False
                    last_push[code] = now
                    pub_cache[code] = snapshot_json(room)
                    for c in room_conns.values():
                        c.mark_state()
            except Exception as e:  # never let one room take down the loop
                print(f"[room {code}] error: {e!r}")


def _versioned_index() -> str:
    """index.html with ?v=<content hash> on our CSS/JS, so browsers never mix an old script with new HTML."""
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    for name in ("app.js", "style.css"):
        digest = hashlib.sha1((STATIC / name).read_bytes()).hexdigest()[:10]
        html = html.replace(f"/static/{name}", f"/static/{name}?v={digest}")
    return html


INDEX_HTML = _versioned_index()


async def index(request):
    html = _versioned_index() if os.environ.get("DEV") else INDEX_HTML
    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})


async def health(request):
    return JSONResponse({"ok": True, "rooms": len(rooms),
                         "connections": sum(len(c) for c in conns.values())})


@contextlib.asynccontextmanager
async def lifespan(app):
    task = asyncio.create_task(game_loop())
    yield
    task.cancel()


app = Starlette(
    routes=[
        Route("/", index),
        Route("/r/{code}", index),
        Route("/healthz", health),
        WebSocketRoute("/ws", ws_endpoint),
        Mount("/static", StaticFiles(directory=STATIC), name="static"),
    ],
    lifespan=lifespan,
)
