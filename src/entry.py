"""Orb Rush - a tiny multiplayer game server running as a Cloudflare Python Worker.

Default    - the Worker entry point. Routes /ws?room=NAME to that room's Durable Object.
             Everything else (the game page) is served from ./public by the assets binding.
GameRoom   - one Durable Object per room. Holds the orbs and all connected players.
             Uses the WebSocket Hibernation API, so an idle room is evicted from memory
             (and stops billing) while sockets stay open. Per-player state is stored in
             each socket's attachment and the orbs in storage, so both survive hibernation.

Movement model ("browser simulates, server validates and arbitrates"):
  * Each browser runs the slippery-ground physics for its own orb (using PHYSICS below,
    sent in the welcome message) and reports position + velocity ~20 times per second.
  * The server checks every report against a speed budget and a message rate limit
    (anti-cheat), and resolves player-vs-player collisions itself, so everyone sees
    the same bounce.
  * Whenever the server overrides a player's state it bumps that player's `epoch`.
    The browser echoes its epoch on every move, so moves sent before the browser saw
    the correction are ignored instead of undoing it.
"""

import json
import math
import random
import re
import time
import uuid
from urllib.parse import parse_qs, urlparse

from js import WebSocketPair
from workers import DurableObject, Response, WorkerEntrypoint

WORLD = {"w": 800, "h": 600}
PLAYER_R = 16
ORB_R = 8
ORB_COUNT = 8
MAX_PLAYERS = 16

# Slippery-ground movement. The browser simulates its own orb with these values.
PHYSICS = {
    "maxSpeed": 220,    # px/s, top speed
    "accel": 700,       # px/s^2 applied by input (keyboard or pointer)
    "friction": 1.5,    # exponential drag per second; lower = more slippery
    "wallBounce": 0.0,  # fraction of speed kept when hitting an arena wall (0 = stop dead)
    "stopSpeed": 8,     # px/s; with no input, slower than this comes to a stop
}

# Player-vs-player collisions (decided by the server).
RESTITUTION = 0.9       # 1.0 = perfectly elastic bounce, 0 = no bounce
EXTRAPOLATE_MAX = 0.1   # s; how far ahead other players are projected when checking hits

# Anti-cheat.
SPEED_SLACK = 1.15      # allow 15% above max speed for timing jitter
LAG_ALLOWANCE = 0.5     # s of movement that may be "saved up" (absorbs lag bursts)
MSG_RATE = 25           # move messages per second a player may send on average...
MSG_BURST = 40          # ...with bursts up to this many (e.g. after a lag spike)

MAX_BUDGET = PHYSICS["maxSpeed"] * SPEED_SLACK * LAG_ALLOWANCE
PUBLIC_FIELDS = ("id", "name", "color", "x", "y", "vx", "vy", "score")


class Default(WorkerEntrypoint):
    async def fetch(self, request):
        url = urlparse(request.url)

        if url.path == "/ws":
            if request.headers.get("Upgrade") != "websocket":
                return Response("Expected a WebSocket upgrade", status=426)
            room = query_param(url, "room").lower()
            room = re.sub(r"[^a-z0-9_-]", "", room)[:32] or "lobby"
            stub = self.env.GAME_ROOM.get(self.env.GAME_ROOM.idFromName(room))
            return await stub.fetch(getattr(request, "js_object", request))

        return Response("Not found", status=404)


class GameRoom(DurableObject):
    def __init__(self, ctx, env):
        super().__init__(ctx, env)
        self.ctx = ctx
        self.env = env
        self.orbs = None

    async def load_orbs(self):
        if self.orbs is None:
            saved = await self.ctx.storage.get("orbs")
            self.orbs = json.loads(saved) if saved else [make_orb() for _ in range(ORB_COUNT)]

    # ----- new connection -----
    async def fetch(self, request):
        if len(self.ctx.getWebSockets()) >= MAX_PLAYERS:
            return Response("Room is full", status=503)
        await self.load_orbs()

        name = query_param(urlparse(request.url), "name")
        name = re.sub(r"[^\w \-]", "", name).strip()[:16] or "Player"

        client, server = WebSocketPair.new().object_values()
        self.ctx.acceptWebSocket(server)

        now = time.time()
        player = {
            "id": uuid.uuid4().hex[:8],
            "name": name,
            "color": f"hsl({random.randint(0, 359)} 80% 60%)",
            "x": random.randint(PLAYER_R, WORLD["w"] - PLAYER_R),
            "y": random.randint(PLAYER_R, WORLD["h"] - PLAYER_R),
            "vx": 0.0,
            "vy": 0.0,
            "score": 0,
            # server-only bookkeeping
            "epoch": 0,             # bumped whenever the server overrides this player
            "t": now,               # when x/y/vx/vy were last set
            "bt": now,              # when the anti-cheat buckets were last refilled
            "budget": MAX_BUDGET,   # px this player may still move right now
            "tokens": MSG_BURST,    # messages this player may still send right now
        }
        save_player(server, player)

        server.send(json.dumps({
            "type": "welcome",
            "you": player["id"],
            "world": WORLD,
            "playerRadius": PLAYER_R,
            "orbRadius": ORB_R,
            "physics": PHYSICS,
            "players": self.players(),
            "orbs": self.orbs,
        }))
        self.broadcast({"type": "join", "player": public(player)}, skip_id=player["id"])

        return Response(None, status=101, web_socket=client)

    # ----- hibernation handlers (called by the runtime) -----
    async def webSocketMessage(self, ws, message):
        p = load_player(ws)
        if p is None:
            return
        now = time.time()

        # Anti-cheat 1: refill this player's message tokens and movement budget.
        elapsed = max(0.0, now - p["bt"])
        p["bt"] = now
        p["tokens"] = min(MSG_BURST, p["tokens"] + elapsed * MSG_RATE)
        p["budget"] = min(MAX_BUDGET, p["budget"] + elapsed * PHYSICS["maxSpeed"] * SPEED_SLACK)

        # Anti-cheat 2: drop messages above the rate limit.
        if p["tokens"] < 1:
            save_player(ws, p)
            return
        p["tokens"] -= 1

        msg = parse_move(message)
        if msg is None or msg["epoch"] != p["epoch"]:
            # Junk, or a move sent before this player received our last correction.
            save_player(ws, p)
            return
        await self.load_orbs()

        corrected = self.apply_move(p, msg, now)
        bumped = self.resolve_collisions(p, now)
        if bumped:
            corrected = True
        scored = self.collect_orbs(p)

        if corrected:
            p["epoch"] += 1
        save_player(ws, p)

        # Everyone else always hears about the move; the mover only when we changed it.
        self.broadcast(
            {"type": "move", **state(p), "bump": bool(bumped)},
            skip_id=None if corrected else p["id"],
        )
        for q in bumped:
            self.broadcast({"type": "move", **state(q), "bump": True})

        if scored:
            await self.ctx.storage.put("orbs", json.dumps(self.orbs))
            self.broadcast({"type": "score", "id": p["id"], "score": p["score"], "orbs": self.orbs})

    async def webSocketClose(self, ws, code, reason, was_clean):
        self.handle_leave(ws)

    async def webSocketError(self, ws, error):
        self.handle_leave(ws)

    # ----- game rules -----
    def apply_move(self, p, msg, now):
        """Accept the reported position as far as the speed budget allows.
        Returns True if the server had to change it."""
        dx, dy = msg["x"] - p["x"], msg["y"] - p["y"]
        dist = math.hypot(dx, dy)
        if dist > p["budget"]:
            scale = p["budget"] / dist
            dx, dy = dx * scale, dy * scale
        p["budget"] = max(0.0, p["budget"] - math.hypot(dx, dy))

        p["x"] = clamp(p["x"] + dx, PLAYER_R, WORLD["w"] - PLAYER_R)
        p["y"] = clamp(p["y"] + dy, PLAYER_R, WORLD["h"] - PLAYER_R)

        vx, vy = msg["vx"], msg["vy"]
        speed = math.hypot(vx, vy)
        top = PHYSICS["maxSpeed"] * SPEED_SLACK
        if speed > top:
            vx, vy = vx / speed * top, vy / speed * top
        p["vx"], p["vy"], p["t"] = vx, vy, now

        return abs(p["x"] - msg["x"]) > 0.5 or abs(p["y"] - msg["y"]) > 0.5

    def resolve_collisions(self, p, now):
        """Bounce the moving player off anyone they touch. Returns the other players
        that were changed (already saved, with their epoch bumped)."""
        bumped = []
        min_dist = 2 * PLAYER_R
        for other_ws in self.ctx.getWebSockets():
            q = load_player(other_ws)
            if q is None or q["id"] == p["id"]:
                continue

            # Where is q probably right now? Its last report plus a little extrapolation.
            age = clamp(now - q["t"], 0.0, EXTRAPOLATE_MAX)
            qx = clamp(q["x"] + q["vx"] * age, PLAYER_R, WORLD["w"] - PLAYER_R)
            qy = clamp(q["y"] + q["vy"] * age, PLAYER_R, WORLD["h"] - PLAYER_R)

            dx, dy = qx - p["x"], qy - p["y"]
            dist = math.hypot(dx, dy)
            if dist >= min_dist:
                continue

            # Collision normal (from p towards q). Exactly on top of each other: pick one.
            if dist < 1e-6:
                angle = random.uniform(0, 2 * math.pi)
                nx, ny = math.cos(angle), math.sin(angle)
            else:
                nx, ny = dx / dist, dy / dist

            # 1) Push them apart so they never overlap. If q is against a wall, p moves more.
            half = (min_dist - dist) / 2
            q["x"] = clamp(qx + nx * half, PLAYER_R, WORLD["w"] - PLAYER_R)
            q["y"] = clamp(qy + ny * half, PLAYER_R, WORLD["h"] - PLAYER_R)
            p["x"] -= nx * half
            p["y"] -= ny * half
            gap = math.hypot(q["x"] - p["x"], q["y"] - p["y"])
            if gap < min_dist:
                p["x"] -= nx * (min_dist - gap)
                p["y"] -= ny * (min_dist - gap)
            p["x"] = clamp(p["x"], PLAYER_R, WORLD["w"] - PLAYER_R)
            p["y"] = clamp(p["y"], PLAYER_R, WORLD["h"] - PLAYER_R)

            # 2) Exchange momentum along the normal (equal masses). A fast orb hitting a
            #    slow one hands over most of its speed, so it pushes harder.
            closing = (p["vx"] - q["vx"]) * nx + (p["vy"] - q["vy"]) * ny
            if closing > 0:
                impulse = (1 + RESTITUTION) / 2 * closing
                p["vx"] -= impulse * nx
                p["vy"] -= impulse * ny
                q["vx"] += impulse * nx
                q["vy"] += impulse * ny

            q["t"] = now
            q["epoch"] += 1
            save_player(other_ws, q)
            bumped.append(q)
        return bumped

    def collect_orbs(self, p):
        """Orb pickup is decided by the server, so scores can't be faked."""
        scored = False
        for i, orb in enumerate(self.orbs):
            if math.hypot(orb["x"] - p["x"], orb["y"] - p["y"]) < PLAYER_R + ORB_R:
                p["score"] += 1
                self.orbs[i] = make_orb()
                scored = True
        return scored

    # ----- helpers -----
    def handle_leave(self, ws):
        p = load_player(ws)
        try:
            ws.close(1000, "bye")
        except Exception:
            pass  # already closed
        if p:
            self.broadcast({"type": "leave", "id": p["id"]}, skip_id=p["id"])

    def players(self):
        return [public(p) for p in (load_player(ws) for ws in self.ctx.getWebSockets()) if p]

    def broadcast(self, msg, skip_id=None):
        data = json.dumps(msg)
        for ws in self.ctx.getWebSockets():
            p = load_player(ws)
            if p is None or p["id"] == skip_id:
                continue
            try:
                ws.send(data)
            except Exception:
                pass  # socket is closing


# Player state is stored on the socket itself as a JSON string, so it survives hibernation.
def save_player(ws, player):
    ws.serializeAttachment(json.dumps(player))


def load_player(ws):
    raw = ws.deserializeAttachment()
    return json.loads(raw) if isinstance(raw, str) else None


def public(p):
    return {k: p[k] for k in PUBLIC_FIELDS}


def state(p):
    """What clients need to place a player: position, velocity and correction epoch."""
    return {
        "id": p["id"],
        "x": round(p["x"], 1),
        "y": round(p["y"], 1),
        "vx": round(p["vx"], 1),
        "vy": round(p["vy"], 1),
        "epoch": p["epoch"],
    }


def parse_move(message):
    try:
        msg = json.loads(message)
    except (ValueError, TypeError):
        return None
    if not isinstance(msg, dict) or msg.get("type") != "move":
        return None
    values = {k: msg.get(k, 0) for k in ("x", "y", "vx", "vy", "epoch")}
    if not all(is_number(v) for v in values.values()):
        return None
    return values


def make_orb():
    return {
        "x": random.randint(ORB_R * 2, WORLD["w"] - ORB_R * 2),
        "y": random.randint(ORB_R * 2, WORLD["h"] - ORB_R * 2),
    }


def query_param(url, key):
    return parse_qs(url.query).get(key, [""])[0]


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def clamp(v, lo, hi):
    return max(lo, min(hi, v))
