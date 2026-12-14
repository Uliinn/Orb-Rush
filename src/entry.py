"""Orb Rush - a tiny multiplayer game server running as a Cloudflare Python Worker.

Default    - the Worker entry point. Routes /ws?room=NAME to that room's Durable Object.
             Everything else (the game page) is served from ./public by the assets binding.
GameRoom   - one Durable Object per room. Holds the orbs and all connected players.
             Uses the WebSocket Hibernation API, so an idle room is evicted from memory
             (and stops billing) while sockets stay open. Per-player state is stored in
             each socket's attachment and the orbs in storage, so both survive hibernation.
"""

import json
import math
import random
import re
import uuid
from urllib.parse import parse_qs, urlparse

from js import WebSocketPair
from workers import DurableObject, Response, WorkerEntrypoint

WORLD = {"w": 800, "h": 600}
PLAYER_R = 16
ORB_R = 8
ORB_COUNT = 8
MAX_PLAYERS = 16
MAX_STEP = 40  # max distance a player may move per update (basic anti-teleport)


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

        player = {
            "id": uuid.uuid4().hex[:8],
            "name": name,
            "color": f"hsl({random.randint(0, 359)} 80% 60%)",
            "x": random.randint(PLAYER_R, WORLD["w"] - PLAYER_R),
            "y": random.randint(PLAYER_R, WORLD["h"] - PLAYER_R),
            "score": 0,
        }
        save_player(server, player)

        server.send(json.dumps({
            "type": "welcome",
            "you": player["id"],
            "world": WORLD,
            "playerRadius": PLAYER_R,
            "orbRadius": ORB_R,
            "players": self.players(),
            "orbs": self.orbs,
        }))
        self.broadcast({"type": "join", "player": player}, skip_id=player["id"])

        return Response(None, status=101, web_socket=client)

    # ----- hibernation handlers (called by the runtime) -----
    async def webSocketMessage(self, ws, message):
        try:
            msg = json.loads(message)
        except (ValueError, TypeError):
            return
        if not isinstance(msg, dict) or msg.get("type") != "move":
            return

        p = load_player(ws)
        x, y = msg.get("x"), msg.get("y")
        if p is None or not is_number(x) or not is_number(y):
            return
        await self.load_orbs()

        # Clamp the step length and keep the player inside the arena.
        dx, dy = x - p["x"], y - p["y"]
        dist = math.hypot(dx, dy)
        if dist > MAX_STEP:
            dx, dy = dx / dist * MAX_STEP, dy / dist * MAX_STEP
        p["x"] = clamp(p["x"] + dx, PLAYER_R, WORLD["w"] - PLAYER_R)
        p["y"] = clamp(p["y"] + dy, PLAYER_R, WORLD["h"] - PLAYER_R)

        # Orb pickup is decided by the server, so scores can't be faked.
        scored = False
        for i, orb in enumerate(self.orbs):
            if math.hypot(orb["x"] - p["x"], orb["y"] - p["y"]) < PLAYER_R + ORB_R:
                p["score"] += 1
                self.orbs[i] = make_orb()
                scored = True

        save_player(ws, p)

        # If the server adjusted the position, tell the sender as well.
        corrected = abs(p["x"] - x) > 0.5 or abs(p["y"] - y) > 0.5
        self.broadcast(
            {"type": "move", "id": p["id"], "x": p["x"], "y": p["y"]},
            skip_id=None if corrected else p["id"],
        )

        if scored:
            await self.ctx.storage.put("orbs", json.dumps(self.orbs))
            self.broadcast({"type": "score", "id": p["id"], "score": p["score"], "orbs": self.orbs})

    async def webSocketClose(self, ws, code, reason, was_clean):
        self.handle_leave(ws)

    async def webSocketError(self, ws, error):
        self.handle_leave(ws)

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
        return [p for p in (load_player(ws) for ws in self.ctx.getWebSockets()) if p]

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
