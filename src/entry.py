"""Orb Rush - Cloudflare glue for the game in game.py.

Default    - the Worker entry point. Routes /ws?room=NAME to that room's Durable Object.
             Everything else (the game page) is served from ./public by the assets binding.
GameRoom   - one Durable Object per room. Connects WebSockets to a game.Game instance.

The game state lives in memory in `self.game`. Browsers send moves or a heartbeat ping
at least once per second while connected, which keeps the room awake and the game
clock ticking (no timer needed). A copy of each player is kept on their socket
(serializeAttachment) and the orbs in storage, so if the room is ever restarted
(e.g. after a deploy) it rebuilds itself from those.
"""

import json
import re
import time
from urllib.parse import parse_qs, urlparse

from js import WebSocketPair
from workers import DurableObject, Response, WorkerEntrypoint

from game import MAX_PLAYERS, Game, Outbox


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
        self.game = None

    async def load_game(self):
        """Create the game on first use, rebuilding players and orbs if the room restarted."""
        if self.game is None:
            saved = await self.ctx.storage.get("orbs")
            # Local testing only: `wrangler dev --var ENEMIES:off` (never set in the config).
            enemies = str(getattr(self.env, "ENEMIES", "on")) != "off"
            game = Game(now=time.time(), orbs=json.loads(saved) if saved else None, enemies=enemies)
            for ws in self.ctx.getWebSockets():
                p = load_player(ws)
                if p:
                    game.restore_player(p)
            self.game = game
        return self.game

    # ----- new connection -----
    async def fetch(self, request):
        if len(self.ctx.getWebSockets()) >= MAX_PLAYERS:
            return Response("Room is full", status=503)
        game = await self.load_game()

        name = query_param(urlparse(request.url), "name")
        name = re.sub(r"[^\w \-]", "", name).strip()[:16] or "Player"

        client, server = WebSocketPair.new().object_values()
        self.ctx.acceptWebSocket(server)

        out = Outbox()
        player = game.add_player(name, time.time(), out)
        save_player(server, player)
        await self.flush(out)

        return Response(None, status=101, web_socket=client)

    # ----- hibernation handlers (called by the runtime) -----
    async def webSocketMessage(self, ws, message):
        game = await self.load_game()
        p = load_player(ws)
        if p is None:
            return
        if p["id"] not in game.players:
            game.restore_player(p)
        out = Outbox()
        game.handle(p["id"], message, time.time(), out)
        await self.flush(out)

    async def webSocketClose(self, ws, code, reason, was_clean):
        await self.handle_leave(ws)

    async def webSocketError(self, ws, error):
        await self.handle_leave(ws)

    async def handle_leave(self, ws):
        p = load_player(ws)
        try:
            ws.close(1000, "bye")
        except Exception:
            pass  # already closed
        if p:
            game = await self.load_game()
            out = Outbox()
            game.remove_player(p["id"], time.time(), out)
            await self.flush(out, closing_id=p["id"])

    # ----- sending -----
    async def flush(self, out, closing_id=None):
        """Save changed state, then deliver everything the game produced."""
        game = self.game
        sockets = {}
        for ws in self.ctx.getWebSockets():
            p = load_player(ws)
            if p and p["id"] != closing_id:
                sockets[p["id"]] = ws

        for pid in game.dirty:
            if pid in sockets and pid in game.players:
                save_player(sockets[pid], game.players[pid])
        game.dirty.clear()

        if game.orbs_dirty:
            game.orbs_dirty = False
            await self.ctx.storage.put("orbs", json.dumps(game.orbs))

        for only_to, skip, msg in out.items:
            data = json.dumps(msg)
            targets = [sockets[only_to]] if only_to in sockets else [] if only_to else [
                ws for pid, ws in sockets.items() if pid != skip
            ]
            for ws in targets:
                try:
                    ws.send(data)
                except Exception:
                    pass  # socket is closing


# A copy of each player is stored on their socket as JSON, so it survives restarts.
def save_player(ws, player):
    ws.serializeAttachment(json.dumps(player))


def load_player(ws):
    raw = ws.deserializeAttachment()
    return json.loads(raw) if isinstance(raw, str) else None


def query_param(url, key):
    return parse_qs(url.query).get(key, [""])[0]
