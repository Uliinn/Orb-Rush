"""Orb Rush game rules, in plain Python with no Cloudflare imports.

Everything here takes the current time as an argument, so the whole game can be
unit-tested with a fake clock on a normal Python install (see tests/test_game.py).
src/entry.py is the thin layer that connects this to WebSockets and storage.

Core ideas
  * Game clock: the room's time is just `now` (seconds). Nothing is stepped
    frame by frame; things happen at a game time.
  * Paths: anything that moves on its own is a straight-line Path (start point,
    start time, velocity, end time), so its position at any moment is computed,
    not simulated. Browsers animate the same paths.
  * Event queue: upcoming timed events (respawns, enemy retargets, despawns...),
    sorted by time.
  * advance(now): runs every due event in time order and batches the resulting
    changes into one "tick" message. It runs on every incoming player message;
    players that aren't moving send a heartbeat ping about once per second, so the
    room keeps ticking without a fixed-rate timer (which would cost requests).
  * Players: each browser simulates its own orb (slippery physics) and reports
    position + velocity. The server validates it (speed budget, rate limit),
    resolves player-vs-player bounces, and decides orb pickups.
"""

import heapq
import itertools
import json
import math
import random
import uuid

WORLD = {"w": 4000, "h": 3000}  # the whole arena
VIEW = {"w": 800, "h": 600}      # what one player sees; the camera follows their orb
PLAYER_R = 16
ORB_R = 8
# Same orb density as the original 800 x 600 arena with 8 orbs (so 200 here).
ORB_COUNT = round(8 * (WORLD["w"] * WORLD["h"]) / (800 * 600))
MAX_PLAYERS = 16

# Spiky walls, dying and respawning.
SPIKE = 14               # px; spikes stick this far into the arena. Touching a tip kills.
RESPAWN_DELAY = 1.5      # s between dying and coming back
SPAWN_PROTECTION = 1.0   # s after (re)spawning during which you can't die (orb blinks)
SPAWN_MARGIN = 150       # spawn at least this far from the walls...
SPAWN_SPACING = 120      # ...and from other players (best effort)...
SPAWN_ENEMY_GAP = 300    # ...and from enemy triangles (measured to their edge)

# Enemy triangles (moved by the server's event-driven game loop).
ENEMY_R = {"hunter": 14, "wanderer": 56}       # hit radius; wanderers are giants
ENEMY_SPEED = {"hunter": 200, "wanderer": 100}  # px/s, well below players (350): escapable, if you steer early
ENEMY_LIFE = (20.0, 60.0)                      # s, random lifetime
ENEMY_MAX = 12                                 # at most this many at once...
ENEMY_BASE = 2                                 # ...target is ENEMY_BASE + 1 per player
ENEMY_SPAWN_INTERVAL = 1.0                     # s between spawns while below the target
ENEMY_SPAWN_MIN = 400                          # px from any player to the enemy's edge, at least...
ENEMY_SPAWN_PREFERRED = 600                    # ...ideally (off-screen)
RETARGET_EVERY = 3.0                           # s; hunters pick the nearest player again

# Slippery-ground movement. The browser simulates its own orb with these values.
PHYSICS = {
    "maxSpeed": 350,    # px/s, top speed
    "accel": 500,       # px/s^2 applied by input (keyboard or pointer); low = slidey turns
    "friction": 0.4,    # exponential drag per second; lower = more slippery (ice: half speed after ~1.7 s)
    "wallBounce": 0.0,  # fraction of speed kept when hitting an arena wall (0 = stop dead)
    "stopSpeed": 4,     # px/s; with no input, slower than this comes to a stop
    # Score makes you heavier: mass = min(massMax, 1 + score * massPerScore). Input
    # acceleration and drag are divided by mass, so heavy orbs are slow to speed up,
    # turn and stop. Top speed stays the same.
    "massPerScore": 0.1,
    "massMax": 3.0,     # 4 needed ~410 px to brake from top speed: more than you can see ahead
    # A bounce may push an orb past top speed; the extra speed fades at this rate (1/s).
    "overspeedDecay": 2.0,
}

# Player-vs-player collisions (decided by the server).
RESTITUTION = 1.0       # 1.0 = fully elastic (no speed lost in a bounce), 0 = no bounce
EXTRAPOLATE_MAX = 0.1   # s; how far ahead other players are projected when checking hits

# Anti-cheat.
SPEED_SLACK = 1.15      # allow 15% above max speed for timing jitter
LAG_ALLOWANCE = 0.5     # s of movement that may be "saved up" (absorbs lag bursts)
MSG_RATE = 25           # messages per second a player may send on average...
MSG_BURST = 40          # ...with bursts up to this many (e.g. after a lag spike)

# Game loop.
HEARTBEAT = 1.0         # s; browsers that aren't moving send a "ping" this often

MAX_BUDGET = PHYSICS["maxSpeed"] * SPEED_SLACK * LAG_ALLOWANCE
PUBLIC_FIELDS = ("id", "name", "color", "x", "y", "vx", "vy", "score", "dead", "protectedUntil")


# ---------------------------------------------------------------------------
# Building blocks
# ---------------------------------------------------------------------------
class Outbox:
    """Messages produced while handling one event; entry.py sends them afterwards."""

    def __init__(self):
        self.items = []  # (only_to_player_id or None, skip_player_id or None, message)

    def to_all(self, msg, skip=None):
        self.items.append((None, skip, msg))

    def to(self, player_id, msg):
        self.items.append((player_id, None, msg))


class Path:
    """Straight-line movement. Position at time t = start + velocity * (t - t0),
    frozen once t reaches t_end."""

    __slots__ = ("x0", "y0", "t0", "vx", "vy", "t_end")

    def __init__(self, x0, y0, t0, vx=0.0, vy=0.0, t_end=math.inf):
        self.x0, self.y0, self.t0 = x0, y0, t0
        self.vx, self.vy, self.t_end = vx, vy, t_end

    @classmethod
    def towards(cls, x0, y0, tx, ty, speed, t0):
        """Move from (x0, y0) to (tx, ty) at `speed`, arriving at `t_end`."""
        dist = math.hypot(tx - x0, ty - y0)
        if dist < 1e-9 or speed <= 0:
            return cls(x0, y0, t0, 0.0, 0.0, t0)
        return cls(x0, y0, t0, (tx - x0) / dist * speed, (ty - y0) / dist * speed, t0 + dist / speed)

    def at(self, t):
        dt = min(max(t - self.t0, 0.0), self.t_end - self.t0)
        return self.x0 + self.vx * dt, self.y0 + self.vy * dt

    def velocity(self, t):
        return (self.vx, self.vy) if t < self.t_end else (0.0, 0.0)

    def to_dict(self):
        return {
            "x": round(self.x0, 1), "y": round(self.y0, 1), "t": round(self.t0, 3),
            "vx": round(self.vx, 2), "vy": round(self.vy, 2),
            "until": round(self.t_end, 3) if math.isfinite(self.t_end) else None,
        }


def first_contact(ax, ay, avx, avy, bx, by, bvx, bvy, radius, duration):
    """Two circles moving in straight lines: the earliest time in [0, duration] at
    which their centres are within `radius` of each other, or None.
    Exact (no stepping), so fast things can't skip through each other between checks."""
    px, py = ax - bx, ay - by
    vx, vy = avx - bvx, avy - bvy
    c = px * px + py * py - radius * radius
    if c <= 0:
        return 0.0  # already touching
    a = vx * vx + vy * vy
    if a < 1e-12:
        return None  # not moving relative to each other
    b = 2 * (px * vx + py * vy)
    disc = b * b - 4 * a * c
    if disc < 0:
        return None
    t = (-b - math.sqrt(disc)) / (2 * a)
    return t if 0 <= t <= duration else None


class Event:
    __slots__ = ("at", "id", "kind", "data")

    def __init__(self, at, eid, kind, data):
        self.at, self.id, self.kind, self.data = at, eid, kind, data


class EventQueue:
    """Upcoming timed events, earliest first. Cancelling is lazy (skipped when popped)."""

    def __init__(self):
        self._heap = []
        self._ids = itertools.count(1)
        self._cancelled = set()

    def schedule(self, at, kind, **data):
        eid = next(self._ids)
        heapq.heappush(self._heap, (at, eid, Event(at, eid, kind, data)))
        return eid

    def cancel(self, eid):
        self._cancelled.add(eid)

    def pop_due(self, now):
        while self._heap and self._heap[0][0] <= now:
            _, eid, event = heapq.heappop(self._heap)
            if eid in self._cancelled:
                self._cancelled.discard(eid)
                continue
            return event
        return None

    def next_time(self):
        while self._heap and self._heap[0][1] in self._cancelled:
            _, eid, _ = heapq.heappop(self._heap)
            self._cancelled.discard(eid)
        return self._heap[0][0] if self._heap else None

    def clear(self):
        self._heap.clear()
        self._cancelled.clear()

    def __len__(self):
        return len(self._heap) - len(self._cancelled)


# ---------------------------------------------------------------------------
# The game
# ---------------------------------------------------------------------------
class Game:
    def __init__(self, now=0.0, orbs=None, rng=None, enemies=True):
        self.rng = rng or random.Random()
        self.enemies_enabled = enemies  # False only for tests
        self.time = now
        self.players = {}       # id -> player dict
        self.orbs_dirty = False  # orbs changed and must be saved
        if orbs and len(orbs) == ORB_COUNT:
            self.orbs = orbs
        else:  # first start, or saved by an older version with a different world size
            self.orbs = [self.make_orb() for _ in range(ORB_COUNT)]
            self.orbs_dirty = bool(orbs)
        self.events = EventQueue()
        self.handlers = {}      # event kind -> function(game, event, changes)
        self.entities = {}      # things that move on their own (enemies, ...): id -> dict with a Path
        self.dirty = set()      # player ids whose saved copy must be updated
        self.changes = []       # changes waiting for the next batched "tick" message
        self.enemy_ids = itertools.count(1)
        self.spawn_scheduled = False
        self.on("respawn", respawn_player)
        self.on("spawn", spawn_tick)
        self.on("despawn", despawn_enemy)
        self.on("retarget", retarget_hunter)
        self.on("arrive", enemy_arrived)

    # ----- game clock -----
    def on(self, kind, handler):
        """Register what happens when an event of this kind is due."""
        self.handlers[kind] = handler

    def schedule(self, at, kind, **data):
        return self.events.schedule(at, kind, **data)

    def advance(self, now, out):
        """Catch the room up to `now`: run every due event in time order (each at its
        own game time), then send all resulting changes as one batched message."""
        self.run_due(now)
        self.flush(out)

    def run_due(self, now):
        """Run due events in time order. Between two events every enemy moves in a
        straight line, so enemies are swept piece by piece and hits are exact."""
        now = max(now, self.time)  # the clock never runs backwards
        t = self.time
        while (event := self.events.pop_due(now)) is not None:
            at = max(t, event.at)
            self.sweep(t, at)
            t = self.time = at
            handler = self.handlers.get(event.kind)
            if handler:
                handler(self, event, self.changes)
        self.sweep(t, now)
        self.time = now

    def emit(self, change):
        """Queue a change (death, respawn, spawn...) for the next batched tick message."""
        self.changes.append(change)

    def flush(self, out):
        if self.changes:
            out.to_all({"type": "tick", "t": round(self.time, 3), "changes": self.changes})
            self.changes = []

    def reset_world(self):
        """Room became empty: drop everything that lives on the clock."""
        self.events.clear()
        self.entities.clear()
        self.spawn_scheduled = False

    # ----- players joining and leaving -----
    def add_player(self, name, now, out):
        self.advance(now, out)
        x, y = self.safe_spot()
        p = {
            "id": uuid.uuid4().hex[:8],
            "name": name,
            "color": f"hsl({self.rng.randint(0, 359)} 80% 60%)",
            "x": x,
            "y": y,
            "vx": 0.0,
            "vy": 0.0,
            "score": 0,
            "dead": False,
            "protectedUntil": now + SPAWN_PROTECTION,  # can't die until then (orb blinks)
            # server-only bookkeeping
            "epoch": 0,             # bumped whenever the server overrides this player
            "t": now,               # when x/y/vx/vy were last set
            "bt": now,              # when the anti-cheat buckets were last refilled
            "budget": MAX_BUDGET,   # px this player may still move right now
            "tokens": MSG_BURST,    # messages this player may still send right now
        }
        self.players[p["id"]] = p
        self.dirty.add(p["id"])
        self.ensure_spawning(now)  # more players -> more enemies
        out.to(p["id"], self.welcome(p["id"]))
        out.to_all({"type": "join", "player": public(p)}, skip=p["id"])
        return p

    def restore_player(self, p):
        """Re-add a player from their saved copy (after the room was restarted)."""
        p.setdefault("dead", False)          # saved by an older version
        p.setdefault("protectedUntil", 0.0)
        self.players[p["id"]] = p
        if p["dead"]:  # their respawn event was lost with the old room: bring them back now
            self.schedule(self.time, "respawn", player=p["id"])
        self.ensure_spawning(self.time)  # enemies aren't saved; a restarted room spawns new ones

    def remove_player(self, player_id, now, out):
        if self.players.pop(player_id, None) is None:
            return
        self.dirty.discard(player_id)
        self.advance(now, out)
        out.to_all({"type": "leave", "id": player_id})
        if not self.players:
            self.reset_world()

    def welcome(self, player_id):
        return {
            "type": "welcome",
            "you": player_id,
            "now": round(self.time, 3),
            "heartbeat": HEARTBEAT,
            "world": WORLD,
            "view": VIEW,
            "playerRadius": PLAYER_R,
            "orbRadius": ORB_R,
            "spike": SPIKE,
            "physics": PHYSICS,
            "players": [public(p) for p in self.players.values()],
            "orbs": self.orbs,
            "entities": [entity_state(e) for e in self.entities.values()],
        }

    # ----- incoming messages -----
    def top_speed(self, p, t):
        """Fastest p may go at game time t: max speed, or more right after the server
        bounced them faster (that extra fades out, exactly like in the browser)."""
        top, boost = PHYSICS["maxSpeed"], p.get("boost", 0.0)
        if boost <= top:
            return top
        since = t - p.get("boost_t", 0.0)
        if since <= 0:
            return boost
        return top + (boost - top) * math.exp(-PHYSICS["overspeedDecay"] * since)

    def handle(self, player_id, message, now, out):
        p = self.players.get(player_id)
        if p is None:
            return

        # Anti-cheat: refill this player's message tokens and movement budget...
        elapsed = max(0.0, now - p["bt"])
        p["tokens"] = min(MSG_BURST, p["tokens"] + elapsed * MSG_RATE)
        top = self.top_speed(p, p["bt"])  # the start of the interval: the most generous
        p["bt"] = now
        p["budget"] = min(max(MAX_BUDGET, top * SPEED_SLACK * LAG_ALLOWANCE),
                          p["budget"] + elapsed * top * SPEED_SLACK)
        self.dirty.add(player_id)
        # ...and drop messages above the rate limit.
        if p["tokens"] < 1:
            return
        p["tokens"] -= 1

        # Every accepted message (moves and heartbeat pings) drives the game clock.
        self.run_due(now)
        self.handle_move(p, parse_message(message), now, out)
        self.flush(out)  # one batched tick with everything that happened (deaths, respawns...)

    def handle_move(self, p, msg, now, out):
        if msg is None or msg["type"] != "move":
            return  # junk, or a heartbeat ping (already did its job above)
        if p["dead"]:
            return  # waiting to respawn
        if msg["epoch"] != p["epoch"]:
            return  # sent before this player received our last correction

        corrected = self.apply_move(p, msg, now)
        bumped = self.resolve_collisions(p, now)
        if bumped:
            corrected = True

        # Spiky walls and enemy triangles: anyone touching them dies,
        # including players knocked into them.
        for q in (p, *bumped):
            if self.touches_spikes(q):
                self.kill(q, now, "spikes")
            elif self.touches_enemy(q, now):
                self.kill(q, now, "enemy")

        eaten = [] if p["dead"] else self.collect_orbs(p)
        if corrected:
            p["epoch"] += 1

        # Everyone else always hears about the move; the mover only when we changed it.
        # (Players who just died are covered by the "death" change instead.)
        if not p["dead"]:
            out.to_all({"type": "move", **state(p), "bump": bool(bumped)}, skip=None if corrected else p["id"])
        for q in bumped:
            if not q["dead"]:
                out.to_all({"type": "move", **state(q), "bump": True})
        if eaten:
            # Only the orbs that were replaced, not the whole list (200 orbs ~ 4 KB).
            out.to_all({"type": "score", "id": p["id"], "score": p["score"],
                        "orbs": [{"i": i, **self.orbs[i]} for i in eaten]})

    # ----- dying and respawning -----
    def touches_spikes(self, p):
        reach = PLAYER_R + SPIKE
        return (p["x"] <= reach or p["x"] >= WORLD["w"] - reach
                or p["y"] <= reach or p["y"] >= WORLD["h"] - reach)

    def kill(self, p, now, cause):
        """The server decides deaths. Returns True if the player died."""
        if p["dead"] or now < p["protectedUntil"]:
            return False
        was = p["score"]
        p.update(dead=True, score=0, vx=0.0, vy=0.0, t=now)
        self.dirty.add(p["id"])
        self.emit({"kind": "death", "id": p["id"], "x": round(p["x"], 1), "y": round(p["y"], 1),
                   "cause": cause, "was": was, "respawnAt": round(now + RESPAWN_DELAY, 3)})
        self.schedule(now + RESPAWN_DELAY, "respawn", player=p["id"])
        # Hunters chasing this player pick a new target straight away.
        for e in self.entities.values():
            if e["target"] == p["id"]:
                self.schedule_retarget(e, now)
        return True

    def safe_spot(self):
        """A random spot away from the walls and (if possible) from players and enemies."""
        enemies = [(*e["path"].at(self.time), e["r"]) for e in self.entities.values()]
        best, best_score = None, -1.0
        for _ in range(30):
            x = self.rng.uniform(SPAWN_MARGIN, WORLD["w"] - SPAWN_MARGIN)
            y = self.rng.uniform(SPAWN_MARGIN, WORLD["h"] - SPAWN_MARGIN)
            player_gap = min((math.hypot(q["x"] - x, q["y"] - y) for q in self.players.values() if not q["dead"]),
                             default=math.inf)
            enemy_gap = min((math.hypot(ex - x, ey - y) - r for ex, ey, r in enemies), default=math.inf)
            score = min(player_gap / SPAWN_SPACING, enemy_gap / SPAWN_ENEMY_GAP)
            if score >= 1:
                return round(x, 1), round(y, 1)
            if score > best_score:
                best, best_score = (round(x, 1), round(y, 1)), score
        return best

    # ----- enemy triangles -----
    def enemy_target(self):
        if not self.enemies_enabled or not self.players:
            return 0
        return min(ENEMY_MAX, ENEMY_BASE + len(self.players))

    def ensure_spawning(self, at):
        """Make sure a spawn check is coming up (one chain at a time)."""
        if not self.spawn_scheduled and len(self.entities) < self.enemy_target():
            self.schedule(at, "spawn")
            self.spawn_scheduled = True

    def spawn_enemy(self, now):
        hunters = sum(1 for e in self.entities.values() if e["kind"] == "hunter")
        kind = "wanderer" if len(self.entities) - hunters <= hunters else "hunter"
        spot = self.enemy_spawn_spot(ENEMY_R[kind])
        if spot is None:
            return None  # everywhere is too close to a player right now; try again later
        e = {
            "id": f"e{next(self.enemy_ids)}",
            "kind": kind,
            "r": ENEMY_R[kind],
            "speed": ENEMY_SPEED[kind],
            "born": now,
            "dies": now + self.rng.uniform(*ENEMY_LIFE),
            "target": None,
            "path": Path(spot[0], spot[1], now),
            "retarget_event": None,
        }
        self.entities[e["id"]] = e
        self.schedule(e["dies"], "despawn", enemy=e["id"])
        if kind == "hunter":
            self.retarget(e, now)
            e["retarget_event"] = self.schedule(now + RETARGET_EVERY, "retarget", enemy=e["id"])
        else:
            self.wander(e, now)
        self.emit({"kind": "enemy", "entity": entity_state(e)})
        return e

    def enemy_spawn_spot(self, r):
        """Random spot whose edge (radius r) is at least ENEMY_SPAWN_MIN from every living
        player (ideally off-screen), fully inside the walls."""
        margin = max(SPAWN_MARGIN, SPIKE + r + 20)
        living = [p for p in self.players.values() if not p["dead"]]
        best, best_gap = None, -1.0
        for _ in range(40):
            x = self.rng.uniform(margin, WORLD["w"] - margin)
            y = self.rng.uniform(margin, WORLD["h"] - margin)
            gap = min((math.hypot(p["x"] - x, p["y"] - y) for p in living), default=math.inf) - r
            if gap >= ENEMY_SPAWN_PREFERRED:
                return round(x, 1), round(y, 1)
            if gap > best_gap:
                best, best_gap = (round(x, 1), round(y, 1)), gap
        return best if best_gap >= ENEMY_SPAWN_MIN else None

    def wander(self, e, now):
        """Head for a random spot; an 'arrive' event fires when it gets there."""
        x, y = e["path"].at(now)
        margin = SPIKE + e["r"] + 60
        tx = self.rng.uniform(margin, WORLD["w"] - margin)
        ty = self.rng.uniform(margin, WORLD["h"] - margin)
        e["path"] = Path.towards(x, y, tx, ty, e["speed"], now)
        self.schedule(e["path"].t_end, "arrive", enemy=e["id"])

    def retarget(self, e, now):
        """Hunters chase the nearest living player; with nobody around they wander."""
        x, y = e["path"].at(now)
        living = [p for p in self.players.values() if not p["dead"]]
        if living:
            target = min(living, key=lambda p: math.hypot(p["x"] - x, p["y"] - y))
            e["target"] = target["id"]
            self.aim_hunter(e, now)
        else:
            e["target"] = None
            self.wander(e, now)

    def schedule_retarget(self, e, at):
        if e["retarget_event"]:
            self.events.cancel(e["retarget_event"])
        e["retarget_event"] = self.schedule(at, "retarget", enemy=e["id"])

    def aim_hunter(self, e, now):
        """Point a hunter's straight-line path at its target's current position."""
        target = self.players.get(e["target"]) if e["target"] else None
        if target is None or target["dead"]:
            return  # keep going straight until the next retarget
        x, y = e["path"].at(now)
        e["path"] = Path.towards(x, y, target["x"], target["y"], e["speed"], now)

    def sweep(self, t0, t1):
        """Move enemies from t0 to t1 and kill any player they touch on the way.
        Exact: uses the moment the two circles first touch, so a fast enemy can't
        pass through a player between two checks."""
        if not self.entities:
            return
        for e in self.entities.values():
            if e["kind"] == "hunter":
                self.aim_hunter(e, t0)
        dt = t1 - t0
        if dt <= 0:
            return
        for e in list(self.entities.values()):
            x0, y0 = e["path"].at(t0)
            x1, y1 = e["path"].at(t1)
            vx, vy = (x1 - x0) / dt, (y1 - y0) / dt
            for p in self.players.values():
                if p["dead"]:
                    continue
                hit = first_contact(x0, y0, vx, vy, p["x"], p["y"], 0.0, 0.0, PLAYER_R + e["r"], dt)
                if hit is not None:
                    self.kill(p, t0 + hit, "enemy")

    def touches_enemy(self, p, now):
        for e in self.entities.values():
            reach = PLAYER_R + e["r"]
            x, y = e["path"].at(now)
            if (x - p["x"]) ** 2 + (y - p["y"]) ** 2 < reach * reach:
                return True
        return False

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
        top = self.top_speed(p, now) * SPEED_SLACK
        if speed > top:
            vx, vy = vx / speed * top, vy / speed * top
        p["vx"], p["vy"], p["t"] = vx, vy, now

        return abs(p["x"] - msg["x"]) > 0.5 or abs(p["y"] - msg["y"]) > 0.5

    def resolve_collisions(self, p, now):
        """Bounce the moving player off anyone they touch. Returns the other players
        that were changed (with their epoch bumped)."""
        bumped = []
        min_dist = 2 * PLAYER_R
        for q in self.players.values():
            if q["id"] == p["id"] or q["dead"]:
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
                angle = self.rng.uniform(0, 2 * math.pi)
                nx, ny = math.cos(angle), math.sin(angle)
            else:
                nx, ny = dx / dist, dy / dist

            mp, mq = mass(p), mass(q)

            # 1) Push them apart so they never overlap; the heavier orb moves less.
            #    If q is against a wall, p moves more.
            overlap = min_dist - dist
            q_share = overlap * mp / (mp + mq)
            q["x"] = clamp(qx + nx * q_share, PLAYER_R, WORLD["w"] - PLAYER_R)
            q["y"] = clamp(qy + ny * q_share, PLAYER_R, WORLD["h"] - PLAYER_R)
            p["x"] -= nx * (overlap - q_share)
            p["y"] -= ny * (overlap - q_share)
            gap = math.hypot(q["x"] - p["x"], q["y"] - p["y"])
            if gap < min_dist:
                p["x"] -= nx * (min_dist - gap)
                p["y"] -= ny * (min_dist - gap)
            p["x"] = clamp(p["x"], PLAYER_R, WORLD["w"] - PLAYER_R)
            p["y"] = clamp(p["y"], PLAYER_R, WORLD["h"] - PLAYER_R)

            # 2) Exchange momentum along the normal (elastic, unequal masses). A heavy
            #    orb barely moves when a light one hits it, and sends a light one flying.
            closing = (p["vx"] - q["vx"]) * nx + (p["vy"] - q["vy"]) * ny
            if closing > 0:
                impulse = (1 + RESTITUTION) * closing / (1 / mp + 1 / mq)
                p["vx"] -= impulse / mp * nx
                p["vy"] -= impulse / mp * ny
                q["vx"] += impulse / mq * nx
                q["vy"] += impulse / mq * ny
                for o in (p, q):  # may now be faster than top speed: allow it briefly
                    o["boost"], o["boost_t"] = math.hypot(o["vx"], o["vy"]), now

            q["t"] = now
            q["epoch"] += 1
            self.dirty.add(q["id"])
            bumped.append(q)
        return bumped

    def collect_orbs(self, p):
        """Orb pickup is decided by the server, so scores can't be faked.
        Returns the indexes of the orbs that were eaten (and replaced)."""
        reach = PLAYER_R + ORB_R
        eaten = []
        for i, orb in enumerate(self.orbs):
            dx, dy = orb["x"] - p["x"], orb["y"] - p["y"]
            if abs(dx) < reach and abs(dy) < reach and dx * dx + dy * dy < reach * reach:
                p["score"] += 1
                self.orbs[i] = self.make_orb()
                eaten.append(i)
        if eaten:
            self.orbs_dirty = True
        return eaten

    def make_orb(self):
        return {
            "x": self.rng.randint(ORB_R * 2, WORLD["w"] - ORB_R * 2),
            "y": self.rng.randint(ORB_R * 2, WORLD["h"] - ORB_R * 2),
        }


# ---------------------------------------------------------------------------
# Timed events
# ---------------------------------------------------------------------------
def respawn_player(game, event, changes):
    """Event: a dead player comes back at a safe spot, briefly protected."""
    p = game.players.get(event.data["player"])
    if p is None or not p["dead"]:
        return  # left the room meanwhile
    x, y = game.safe_spot()
    p.update(x=x, y=y, vx=0.0, vy=0.0, dead=False, t=event.at, boost=0.0,
             protectedUntil=event.at + SPAWN_PROTECTION, budget=MAX_BUDGET)
    p["epoch"] += 1  # anything their browser sent before this is now stale
    game.dirty.add(p["id"])
    changes.append({"kind": "respawn", **state(p), "protectedUntil": round(p["protectedUntil"], 3)})


def spawn_tick(game, event, changes):
    """Event: spawn one enemy if below the target count, and keep going until there."""
    game.spawn_scheduled = False
    if len(game.entities) < game.enemy_target():
        game.spawn_enemy(event.at)
    game.ensure_spawning(event.at + ENEMY_SPAWN_INTERVAL)


def despawn_enemy(game, event, changes):
    """Event: an enemy's lifetime is over. A replacement spawns shortly after."""
    e = game.entities.pop(event.data["enemy"], None)
    if e is None:
        return
    if e["retarget_event"]:
        game.events.cancel(e["retarget_event"])
    changes.append({"kind": "enemy", "remove": e["id"]})
    game.ensure_spawning(event.at + ENEMY_SPAWN_INTERVAL)


def retarget_hunter(game, event, changes):
    """Event (every 3 s per hunter): chase whoever is nearest now."""
    e = game.entities.get(event.data["enemy"])
    if e is None:
        return
    game.retarget(e, event.at)
    e["retarget_event"] = game.schedule(event.at + RETARGET_EVERY, "retarget", enemy=e["id"])
    changes.append({"kind": "enemy", "entity": entity_state(e)})


def enemy_arrived(game, event, changes):
    """Event: a wandering enemy reached its spot; pick a new one."""
    e = game.entities.get(event.data["enemy"])
    if e is None or e["target"] is not None or abs(e["path"].t_end - event.at) > 1e-6:
        return  # gone, chasing someone, or an old event from a path that has since changed
    game.wander(e, event.at)
    changes.append({"kind": "enemy", "entity": entity_state(e)})


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def mass(p):
    """Heavier with a higher score (the server's own score, so it can't be faked)."""
    return min(PHYSICS["massMax"], 1 + p["score"] * PHYSICS["massPerScore"])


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


def entity_state(e):
    """What clients need to animate an enemy: its path (wanderers follow it exactly),
    its target (hunters steer towards that player locally), speed and lifetime."""
    return {
        "id": e["id"],
        "kind": e["kind"],
        "r": e["r"],
        "path": e["path"].to_dict(),
        "target": e.get("target"),
        "speed": e.get("speed", 0),
        "born": round(e.get("born", 0.0), 3),
        "dies": round(e.get("dies", 0.0), 3),
    }


def parse_message(message):
    try:
        msg = json.loads(message)
    except (ValueError, TypeError):
        return None
    if not isinstance(msg, dict):
        return None
    if msg.get("type") == "ping":
        return {"type": "ping"}
    if msg.get("type") != "move":
        return None
    values = {k: msg.get(k, 0) for k in ("x", "y", "vx", "vy", "epoch")}
    if not all(is_number(v) for v in values.values()):
        return None
    return {"type": "move", **values}


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def clamp(v, lo, hi):
    return max(lo, min(hi, v))
