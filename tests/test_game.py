"""Unit tests for the game rules, using a fake clock. Run from the project root:

    python -m unittest discover -s tests -v
"""

import json
import math
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import game as g  # noqa: E402
from game import EventQueue, Game, Outbox, Path, first_contact  # noqa: E402


def move(p, x, y, vx=0.0, vy=0.0, epoch=None):
    return json.dumps({"type": "move", "x": x, "y": y, "vx": vx, "vy": vy,
                       "epoch": p["epoch"] if epoch is None else epoch})


def sent(out, msg_type):
    return [m for _, _, m in out.items if m["type"] == msg_type]


class EventQueueTests(unittest.TestCase):
    def test_pops_in_time_order_and_skips_cancelled(self):
        q = EventQueue()
        q.schedule(3.0, "c")
        b = q.schedule(2.0, "b")
        q.schedule(1.0, "a")
        q.cancel(b)
        kinds = [q.pop_due(10).kind for _ in range(2)]
        self.assertEqual(kinds, ["a", "c"])
        self.assertIsNone(q.pop_due(10))

    def test_only_due_events_pop(self):
        q = EventQueue()
        q.schedule(5.0, "later")
        self.assertIsNone(q.pop_due(4.9))
        self.assertEqual(q.next_time(), 5.0)
        self.assertEqual(q.pop_due(5.0).kind, "later")


class PathTests(unittest.TestCase):
    def test_towards_arrives_and_stops(self):
        p = Path.towards(0, 0, 300, 400, speed=100, t0=10.0)  # 500 px at 100 px/s
        self.assertAlmostEqual(p.t_end, 15.0)
        self.assertEqual(p.at(10.0), (0, 0))
        x, y = p.at(12.5)
        self.assertAlmostEqual(x, 150)
        self.assertAlmostEqual(y, 200)
        self.assertEqual(p.at(99), p.at(15.0))  # frozen at the target
        self.assertEqual(p.velocity(16), (0.0, 0.0))

    def test_to_dict_is_json_safe(self):
        json.dumps(Path(1, 2, 3, 4, 5).to_dict())  # infinite end time must not break JSON


class FirstContactTests(unittest.TestCase):
    def test_head_on(self):
        # A at x=0 moving right at 100, B still at x=100, touching when 20 apart -> t=0.8
        t = first_contact(0, 0, 100, 0, 100, 0, 0, 0, radius=20, duration=5)
        self.assertAlmostEqual(t, 0.8)

    def test_fast_object_cannot_tunnel(self):
        # Moves 1000 px in one 1 s interval, straight through a still target.
        t = first_contact(0, 0, 1000, 0, 500, 0, 0, 0, radius=30, duration=1)
        self.assertAlmostEqual(t, 0.47)

    def test_miss_and_out_of_window(self):
        self.assertIsNone(first_contact(0, 0, 100, 0, 100, 100, 0, 0, radius=20, duration=5))
        self.assertIsNone(first_contact(0, 0, 100, 0, 1000, 0, 0, 0, radius=20, duration=1))
        self.assertEqual(first_contact(0, 0, 0, 0, 5, 0, 0, 0, radius=20, duration=1), 0.0)


class GameClockTests(unittest.TestCase):
    def setUp(self):
        self.game = Game(now=100.0, rng=random.Random(1))

    def test_events_run_in_order_at_their_own_time(self):
        seen = []
        self.game.on("ping", lambda game, ev, changes: seen.append((ev.data["n"], game.time)))
        self.game.schedule(103.0, "ping", n=2)
        self.game.schedule(101.0, "ping", n=1)
        self.game.advance(110.0, Outbox())
        self.assertEqual(seen, [(1, 101.0), (2, 103.0)])
        self.assertEqual(self.game.time, 110.0)

    def test_events_scheduled_while_catching_up_also_run(self):
        # A repeating event every 3 s: one big jump must catch up all of them.
        times = []

        def repeat(game, ev, changes):
            times.append(ev.at)
            game.schedule(ev.at + 3, "repeat")

        self.game.on("repeat", repeat)
        self.game.schedule(100.0, "repeat")
        self.game.advance(110.0, Outbox())
        self.assertEqual(times, [100.0, 103.0, 106.0, 109.0])

    def test_changes_are_batched_into_one_tick(self):
        self.game.on("spawn", lambda game, ev, changes: changes.append({"spawn": ev.data["n"]}))
        for n in range(3):
            self.game.schedule(101.0 + n, "spawn", n=n)
        out = Outbox()
        self.game.advance(105.0, out)
        ticks = sent(out, "tick")
        self.assertEqual(len(ticks), 1)
        self.assertEqual(len(ticks[0]["changes"]), 3)

    def test_nothing_sent_when_nothing_changed(self):
        out = Outbox()
        self.game.advance(200.0, out)
        self.assertEqual(out.items, [])

    def test_clock_never_runs_backwards(self):
        self.game.advance(150.0, Outbox())
        self.game.advance(120.0, Outbox())
        self.assertEqual(self.game.time, 150.0)

    def test_heartbeat_ping_drives_the_clock(self):
        p = self.game.add_player("Alice", 100.0, Outbox())
        fired = []
        self.game.on("x", lambda game, ev, changes: fired.append(ev.at))
        self.game.schedule(100.5, "x")
        self.game.handle(p["id"], json.dumps({"type": "ping"}), 101.0, Outbox())
        self.assertEqual(fired, [100.5])

    def test_empty_room_resets_the_world(self):
        p = self.game.add_player("Alice", 100.0, Outbox())
        self.game.schedule(200.0, "something")
        self.game.entities["e1"] = {"id": "e1", "kind": "test", "path": Path(0, 0, 100)}
        self.game.remove_player(p["id"], 101.0, Outbox())
        self.assertEqual(len(self.game.events), 0)
        self.assertEqual(self.game.entities, {})


class WorldTests(unittest.TestCase):
    def test_orb_density_scales_with_area(self):
        self.assertEqual(g.ORB_COUNT, 200)  # 8 orbs per 800 x 600, world is 25x that area
        self.assertEqual(len(Game().orbs), g.ORB_COUNT)

    def test_orbs_saved_by_older_version_are_replaced(self):
        old = [{"x": 10, "y": 10}] * 8
        game = Game(orbs=old)
        self.assertEqual(len(game.orbs), g.ORB_COUNT)
        self.assertTrue(game.orbs_dirty, "new orbs must be saved")
        self.assertFalse(Game(orbs=game.orbs).orbs_dirty)

    def test_players_spawn_inside_world_away_from_walls(self):
        game = Game(rng=random.Random(3))
        for _ in range(50):
            p = game.add_player("P", 0.0, Outbox())
            self.assertTrue(g.SPAWN_MARGIN <= p["x"] <= g.WORLD["w"] - g.SPAWN_MARGIN)
            self.assertTrue(g.SPAWN_MARGIN <= p["y"] <= g.WORLD["h"] - g.SPAWN_MARGIN)

    def test_welcome_includes_view(self):
        game = Game()
        p = game.add_player("P", 0.0, Outbox())
        self.assertEqual(game.welcome(p["id"])["view"], g.VIEW)

    def test_score_message_only_sends_replaced_orbs(self):
        game = Game(rng=random.Random(4))
        p = game.add_player("P", 0.0, Outbox())
        orb = game.orbs[17]
        p.update(x=orb["x"] - 3.0, y=float(orb["y"]))
        out = Outbox()
        game.handle(p["id"], move(p, orb["x"], orb["y"]), 1.0, out)
        scores = sent(out, "score")
        self.assertEqual(len(scores), 1)
        self.assertEqual([o["i"] for o in scores[0]["orbs"]], [17])
        self.assertLess(len(json.dumps(scores[0])), 200)


class DeathTests(unittest.TestCase):
    def setUp(self):
        self.game = Game(now=0.0, rng=random.Random(5), enemies=False)
        self.a = self.game.add_player("Alice", 0.0, Outbox())
        self.b = self.game.add_player("Bob", 0.0, Outbox())
        self.a.update(x=500.0, y=500.0, score=7)
        self.b.update(x=1500.0, y=1500.0)

    def changes(self, out, kind):
        return [c for m in sent(out, "tick") for c in m["changes"] if c["kind"] == kind]

    def walk(self, p, x, y, now):
        out = Outbox()
        self.game.handle(p["id"], move(p, x, y), now, out)
        return out

    def test_touching_the_spikes_kills_and_resets_score(self):
        reach = g.PLAYER_R + g.SPIKE
        self.a.update(x=reach + 20.0)
        out = self.walk(self.a, reach, 500.0, 5.0)
        deaths = self.changes(out, "death")
        self.assertEqual(len(deaths), 1)
        self.assertEqual(deaths[0]["id"], self.a["id"])
        self.assertEqual(deaths[0]["was"], 7)
        self.assertTrue(self.a["dead"])
        self.assertEqual(self.a["score"], 0)
        self.assertEqual([m for m in sent(out, "move") if m["id"] == self.a["id"]], [],
                         "a dead player's last move is replaced by the death change")

    def test_close_to_the_spikes_is_safe(self):
        reach = g.PLAYER_R + g.SPIKE
        self.a.update(x=reach + 20.0)
        self.walk(self.a, reach + 1, 500.0, 5.0)
        self.assertFalse(self.a["dead"])

    def test_dead_players_are_frozen_and_respawn_protected(self):
        reach = g.PLAYER_R + g.SPIKE
        self.a.update(x=reach + 10.0)
        self.walk(self.a, reach, 500.0, 5.0)
        epoch = self.a["epoch"]
        self.walk(self.a, 600.0, 500.0, 5.5)  # ignored while dead
        self.assertTrue(self.a["dead"])

        # The respawn is a timed event: any message after 1.5 s brings Alice back.
        out = Outbox()
        self.game.handle(self.b["id"], json.dumps({"type": "ping"}), 5.0 + g.RESPAWN_DELAY + 0.01, out)
        respawns = self.changes(out, "respawn")
        self.assertEqual(len(respawns), 1)
        self.assertFalse(self.a["dead"])
        self.assertGreater(self.a["epoch"], epoch, "moves sent before the respawn are stale")
        self.assertAlmostEqual(self.a["protectedUntil"], 5.0 + g.RESPAWN_DELAY + g.SPAWN_PROTECTION)
        self.assertGreaterEqual(min(self.a["x"], self.a["y"]), g.SPAWN_MARGIN)

        # Spawn protection: touching spikes right after respawning doesn't kill.
        self.a.update(x=reach + 5.0, y=500.0)
        self.walk(self.a, reach, 500.0, 6.6)
        self.assertFalse(self.a["dead"])

    def test_knocked_into_the_spikes_dies(self):
        reach = g.PLAYER_R + g.SPIKE
        self.a.update(x=reach + 2.0, y=500.0, vx=0.0, vy=0.0, t=5.0, score=0)  # resting next to the spikes
        self.b.update(x=reach + 40.0, y=500.0, vx=-220.0, vy=0.0, t=5.0)
        out = self.walk(self.b, reach + 30.0, 500.0, 5.0)  # Bob slams into Alice
        self.assertTrue(self.a["dead"], "the server pushed Alice into the spikes")
        self.assertFalse(self.b["dead"])
        self.assertEqual([c["id"] for c in self.changes(out, "death")], [self.a["id"]])

    def test_leaving_while_dead_cancels_nothing_bad(self):
        reach = g.PLAYER_R + g.SPIKE
        self.a.update(x=reach + 10.0)
        self.walk(self.a, reach, 500.0, 5.0)
        self.game.remove_player(self.a["id"], 5.5, Outbox())
        self.game.advance(10.0, Outbox())  # respawn event fires for a player who left: no crash
        self.assertNotIn(self.a["id"], self.game.players)

    def test_restored_dead_player_respawns(self):
        saved = dict(self.a, dead=True)
        game = Game(now=100.0)
        game.restore_player(saved)
        game.advance(100.0, Outbox())
        self.assertFalse(game.players[saved["id"]]["dead"])

    def test_spawn_avoids_other_players(self):
        game = Game(rng=random.Random(6))
        players = [game.add_player("P", 0.0, Outbox()) for _ in range(16)]
        for p in players:
            others = [math.hypot(p["x"] - q["x"], p["y"] - q["y"]) for q in players if q is not p]
            self.assertGreaterEqual(min(others), g.SPAWN_SPACING)


class EnemyTests(unittest.TestCase):
    def setUp(self):
        self.game = Game(now=0.0, rng=random.Random(7))
        self.a = self.game.add_player("Alice", 0.0, Outbox())
        self.a.update(x=2000.0, y=1500.0, protectedUntil=0.0)

    def ping(self, t, p=None):
        out = Outbox()
        self.game.handle((p or self.a)["id"], json.dumps({"type": "ping"}), t, out)
        return out

    def enemy_changes(self, out):
        return [c for m in sent(out, "tick") for c in m["changes"] if c["kind"] == "enemy"]

    def hold_still(self, until, step=1.0, start=0.0):
        """Alice stands still and pings once per second (like the browser heartbeat)."""
        t = start
        while t < until:
            t = min(until, t + step)
            self.ping(t)
            if self.a["dead"]:
                return t
        return t

    def test_spawns_up_to_target_one_per_second(self):
        self.assertEqual(self.game.enemy_target(), 3)  # 2 + 1 player
        self.ping(0.0)
        self.assertEqual(len(self.game.entities), 1)
        self.ping(2.5)
        self.assertEqual(len(self.game.entities), 3)
        self.ping(10.0)
        self.assertEqual(len(self.game.entities), 3)

    def test_spawn_far_from_players_and_mixed_types(self):
        self.game.enemy_target = lambda: 12
        self.a.update(protectedUntil=math.inf)  # keep Alice alive in the middle
        spawns = []
        t = 0.0
        while len(self.game.entities) < 12 and t < 30:
            out = self.ping(t)
            # A spawn message carries the enemy's path starting at its birth time.
            spawns += [c["entity"] for c in self.enemy_changes(out)
                       if "entity" in c and c["entity"]["path"]["t"] == c["entity"]["born"]]
            t += 1.0
        kinds = [e["kind"] for e in self.game.entities.values()]
        self.assertEqual(len(kinds), 12)
        self.assertEqual(kinds.count("hunter"), 6)
        self.assertGreaterEqual(len(spawns), 12)
        for s in spawns:
            gap = math.hypot(s["path"]["x"] - 2000, s["path"]["y"] - 1500)
            self.assertGreaterEqual(gap, g.ENEMY_SPAWN_MIN)

    def test_max_count_scales_with_players(self):
        for i in range(20):
            self.game.players[f"p{i}"] = dict(self.a, id=f"p{i}")
        self.assertEqual(self.game.enemy_target(), g.ENEMY_MAX)

    def test_lifetime_and_replacement(self):
        self.ping(0.0)
        first = set(self.game.entities)
        dies = {e["dies"] for e in self.game.entities.values()}
        self.assertTrue(all(g.ENEMY_LIFE[0] <= d <= g.ENEMY_LIFE[1] for d in dies))
        # Jump 61 s ahead in one go (fake clock): all first enemies are gone, replaced.
        self.a.update(protectedUntil=math.inf)  # keep Alice out of it
        out = self.ping(61.0)
        self.assertTrue(first.isdisjoint(self.game.entities), "the original enemies despawned")
        removed = [c["remove"] for c in self.enemy_changes(out) if "remove" in c]
        self.assertTrue(first <= set(removed))
        self.assertGreater(len(self.game.entities), 0, "replacements spawned")

    def test_wanderer_picks_new_spots(self):
        e = self.game.spawn_enemy(0.0)  # first spawn is a wanderer
        self.assertEqual(e["kind"], "wanderer")
        first_end = e["path"].t_end
        self.a.update(protectedUntil=math.inf)
        out = self.ping(first_end + 0.01)
        self.assertGreater(e["path"].t0, 0, "a new path started on arrival")
        self.assertIn(e["id"], [c["entity"]["id"] for c in self.enemy_changes(out) if "entity" in c])

    def test_hunter_chases_nearest_and_retargets(self):
        self.game.spawn_enemy(0.0)
        h = self.game.spawn_enemy(0.0)
        self.assertEqual(h["kind"], "hunter")
        self.assertEqual(h["target"], self.a["id"])
        start = h["path"].at(0.0)
        d0 = math.hypot(start[0] - 2000, start[1] - 1500)
        self.a.update(protectedUntil=math.inf)
        self.ping(1.0)
        x, y = h["path"].at(1.0)
        self.assertAlmostEqual(d0 - math.hypot(x - 2000, y - 1500), g.ENEMY_SPEED["hunter"], delta=1)

        # A second player appears next to where the hunter will be at 3 s: after the next
        # retarget it switches to Bob.
        b = self.game.add_player("Bob", 1.0, Outbox())
        hx, hy = h["path"].at(3.0)
        vx, vy = h["path"].vx, h["path"].vy
        speed = math.hypot(vx, vy)
        b.update(x=hx - vy / speed * 60, y=hy + vx / speed * 60, protectedUntil=math.inf)
        self.ping(2.0)
        self.assertEqual(h["target"], self.a["id"], "doesn't switch before 3 s")
        out = self.ping(3.01)
        self.assertEqual(h["target"], b["id"], "switched to the closer player at the 3 s retarget")
        self.assertTrue(any(c.get("entity", {}).get("target") == b["id"] for c in self.enemy_changes(out)))

    def test_enemy_cannot_pass_through_a_still_player_between_heartbeats(self):
        # A wanderer heading straight through Alice, who only pings once per second.
        e = self.game.spawn_enemy(0.0)
        e["path"] = Path.towards(1800.0, 1500.0, 2300.0, 1500.0, 120, 0.0)
        e["dies"] = 999.0
        died_at = self.hold_still(5.0)
        self.assertTrue(self.a["dead"], "the enemy touched Alice between two pings")
        self.assertLessEqual(died_at, 2.0)

    def test_hunter_kills_and_retargets(self):
        self.game.spawn_enemy(0.0)
        h = self.game.spawn_enemy(0.0)
        self.hold_still(40.0)
        self.assertTrue(self.a["dead"], "a hunter catches a player who stands still")

    def test_giant_wanderers_have_their_own_hit_radius(self):
        w = self.game.spawn_enemy(0.0)  # first spawn is a wanderer
        h = self.game.spawn_enemy(0.0)
        self.assertEqual((w["kind"], w["r"]), ("wanderer", 4 * h["r"]), "wanderers are 4x hunters")
        self.assertEqual(g.entity_state(w)["r"], w["r"], "browsers get the radius to draw with")
        del self.game.entities[h["id"]]
        reach = g.PLAYER_R + w["r"]
        w["path"] = Path(2000.0 + reach + 3, 1500.0, 0.0)  # just out of reach
        self.game.handle(self.a["id"], move(self.a, 2000.5, 1500.0), 0.2, Outbox())
        self.assertFalse(self.a["dead"], "a near miss doesn't kill")
        w["path"] = Path(2000.0 + reach - 3, 1500.0, 0.0)  # far from a hunter's reach, inside a giant's
        self.game.handle(self.a["id"], move(self.a, 2001.0, 1500.0), 0.4, Outbox())
        self.assertTrue(self.a["dead"], "the giant's whole body kills")

    def test_giants_spawn_far_from_players_and_inside_the_walls(self):
        r = g.ENEMY_R["wanderer"]
        for _ in range(200):
            spot = self.game.enemy_spawn_spot(r)
            self.assertIsNotNone(spot)
            x, y = spot
            self.assertGreaterEqual(math.hypot(x - 2000, y - 1500) - r, g.ENEMY_SPAWN_MIN, "edge 400+ px from Alice")
            self.assertTrue(g.SPIKE + r < x < g.WORLD["w"] - g.SPIKE - r and g.SPIKE + r < y < g.WORLD["h"] - g.SPIKE - r)

    def test_moving_into_an_enemy_kills(self):
        e = self.game.spawn_enemy(0.0)
        e["path"] = Path(2030.0, 1500.0, 0.0)  # parked right next to Alice
        out = Outbox()
        self.game.handle(self.a["id"], move(self.a, 2005.0, 1500.0), 0.5, out)
        self.assertTrue(self.a["dead"])

    def test_spawn_protection_and_safe_respawn(self):
        e = self.game.spawn_enemy(0.0)
        e["path"] = Path(2010.0, 1500.0, 0.0)
        e["dies"] = 999.0
        self.a.update(protectedUntil=5.0)
        self.ping(1.0)
        self.assertFalse(self.a["dead"], "protected players can't be killed")
        x, y = self.game.safe_spot()
        self.assertGreaterEqual(math.hypot(x - 2010, y - 1500), g.SPAWN_ENEMY_GAP)

    def test_empty_room_clears_enemies(self):
        self.ping(3.0)
        self.assertGreater(len(self.game.entities), 0)
        self.game.remove_player(self.a["id"], 4.0, Outbox())
        self.assertEqual(self.game.entities, {})
        b = self.game.add_player("Bob", 10.0, Outbox())
        self.game.handle(b["id"], json.dumps({"type": "ping"}), 10.0, Outbox())
        self.assertEqual(len(self.game.entities), 1, "spawning starts again for the next player")


class MovementTests(unittest.TestCase):
    """Slippery movement, anti-cheat and bouncing, with a fake clock."""

    def setUp(self):
        self.game = Game(now=0.0, rng=random.Random(2), enemies=False)
        self.a = self.game.add_player("Alice", 0.0, Outbox())
        self.b = self.game.add_player("Bob", 0.0, Outbox())
        # Park them apart, standing still.
        self.a.update(x=200.0, y=300.0, vx=0.0, vy=0.0)
        self.b.update(x=600.0, y=300.0, vx=0.0, vy=0.0)
        self.t = 0.0

    def glide(self, p, tx, ty, until=lambda: False, max_steps=400):
        """Honest movement at top speed, 20 updates per second. Returns all messages."""
        out = Outbox()
        speed = g.PHYSICS["maxSpeed"]
        x, y = p["x"], p["y"]
        for _ in range(max_steps):
            dx, dy = tx - x, ty - y
            d = math.hypot(dx, dy)
            if d < 2 or until():
                break
            self.t += 0.05
            step = min(speed * 0.05, d)
            x, y = x + dx / d * step, y + dy / d * step
            self.game.handle(p["id"], move(p, x, y, dx / d * speed, dy / d * speed), self.t, out)
            x, y = p["x"], p["y"]  # adopt any server correction, like the browser does
        return out

    def test_honest_gliding_is_never_corrected(self):
        out = self.glide(self.a, 200, 50)
        corrections = [m for m in sent(out, "move") if m["id"] == self.a["id"] and m["epoch"] > 0]
        self.assertEqual(corrections, [])
        self.assertEqual(self.a["epoch"], 0)

    def test_speed_hack_burst_is_limited(self):
        self.t = 5.0  # budget fully refilled
        out = Outbox()
        x0 = self.a["x"]
        for i in range(300):  # 300 messages at the same instant, 10 px each (more than the budget)
            self.game.handle(self.a["id"], move(self.a, x0 + (i + 1) * 10, 300, epoch=0), self.t, out)
        self.assertLessEqual(self.a["x"] - x0, g.MAX_BUDGET + 0.01)
        self.assertGreater(self.a["epoch"], 0, "cheater should get a correction")

    def test_teleport_is_limited(self):
        self.t = 5.0
        x0 = self.a["x"]
        self.game.handle(self.a["id"], move(self.a, x0 + 2000, 300), self.t, Outbox())
        self.assertAlmostEqual(self.a["x"] - x0, g.MAX_BUDGET, places=3)

    def test_rate_limit(self):
        self.t = 5.0
        out = Outbox()
        for i in range(200):
            self.game.handle(self.a["id"], move(self.a, self.a["x"] + 0.01, 300), self.t, out)
        relayed = [m for m in sent(out, "move") if m["id"] == self.a["id"]]
        self.assertEqual(len(relayed), g.MSG_BURST)

    def test_bounce(self):
        self.t = 5.0
        self.game.orbs = []  # equal masses: nobody picks up an orb (score) on the way
        self.glide(self.b, self.a["x"], self.a["y"], until=lambda: self.b["epoch"] > 0)
        self.assertGreater(self.a["epoch"], 0, "both players are corrected")
        gap = math.hypot(self.a["x"] - self.b["x"], self.a["y"] - self.b["y"])
        self.assertGreaterEqual(gap, 2 * g.PLAYER_R - 1e-6, "no overlap")
        self.assertGreater(-self.a["vx"], 215, "resting Alice is knocked away (to the left) at ~full speed")
        self.assertLess(math.hypot(self.b["vx"], self.b["vy"]), 5, "Bob hands over all his momentum and stops")
        # Fully elastic: no kinetic energy lost (Bob hit at top speed, Alice was resting).
        energy = sum(p["vx"] ** 2 + p["vy"] ** 2 for p in (self.a, self.b))
        self.assertAlmostEqual(energy, g.PHYSICS["maxSpeed"] ** 2, delta=1e-6 * energy)

    def test_glancing_bounce_conserves_energy(self):
        # Two moving orbs touching at an angle: total speed² is kept exactly.
        self.t = 5.0
        self.a.update(x=300.0, y=300.0, vx=0.0, vy=150.0, t=self.t)
        self.b.update(x=325.0, y=310.0, vx=-200.0, vy=0.0, t=self.t)  # overlapping, moving in
        before = 150.0 ** 2 + 200.0 ** 2
        self.game.resolve_collisions(self.b, self.t)
        after = sum(p["vx"] ** 2 + p["vy"] ** 2 for p in (self.a, self.b))
        self.assertAlmostEqual(after, before, delta=1e-6 * before)

    def test_stale_move_is_ignored(self):
        self.t = 5.0
        self.glide(self.b, self.a["x"], self.a["y"], until=lambda: self.b["epoch"] > 0)
        before = (self.a["x"], self.a["y"])
        self.game.handle(self.a["id"], move(self.a, 200, 300, epoch=self.a["epoch"] - 1), self.t + 0.05, Outbox())
        self.assertEqual((self.a["x"], self.a["y"]), before)

    def test_junk_is_ignored(self):
        for junk in ["not json", "[]", json.dumps({"type": "move", "x": "NaN"}), json.dumps({"type": "?"})]:
            self.game.handle(self.a["id"], junk, 1.0, Outbox())
        self.assertEqual((self.a["x"], self.a["y"]), (200.0, 300.0))

    # ----- score makes you heavier -----
    def test_mass_grows_with_score_and_is_capped(self):
        self.assertEqual(g.mass({"score": 0}), 1.0)
        self.assertAlmostEqual(g.mass({"score": 10}), 2.0)
        self.assertEqual(g.mass({"score": 500}), g.PHYSICS["massMax"])

    def bounce_head_on(self, a_score, b_score):
        """Bob (b_score) glides at top speed into a resting Alice (a_score)."""
        self.game.orbs = []
        self.a.update(score=a_score, x=2000.0)  # mid-arena: room to fly off
        self.b.update(score=b_score, x=2400.0)
        self.t = 5.0
        self.glide(self.b, self.a["x"], self.a["y"], until=lambda: self.b["epoch"] > 0)
        ma, mb = g.mass(self.a), g.mass(self.b)
        return ma, mb

    def assert_elastic(self, ma, mb):
        top = g.PHYSICS["maxSpeed"]
        momentum = ma * self.a["vx"] + mb * self.b["vx"]
        energy = ma * self.a["vx"] ** 2 + mb * self.b["vx"] ** 2
        self.assertAlmostEqual(momentum, -mb * top, delta=1e-6 * top * mb)
        self.assertAlmostEqual(energy, mb * top ** 2, delta=1e-6 * energy)

    def test_light_orb_barely_moves_a_heavy_one(self):
        ma, mb = self.bounce_head_on(a_score=20, b_score=0)  # Alice weighs 3, Bob 1
        top = g.PHYSICS["maxSpeed"]
        self.assertAlmostEqual(-self.a["vx"], 2 * mb / (ma + mb) * top, delta=1, msg="heavy Alice only gets half")
        self.assertGreater(self.b["vx"], 0.4 * top, "light Bob bounces back")
        self.assert_elastic(ma, mb)

    def test_heavy_orb_sends_a_light_one_flying_faster_than_top_speed(self):
        ma, mb = self.bounce_head_on(a_score=0, b_score=20)  # Bob weighs 3, Alice 1
        top = g.PHYSICS["maxSpeed"]
        self.assertAlmostEqual(-self.a["vx"], 1.5 * top, delta=1, msg="light Alice flies off at 1.5x top speed")
        self.assertLess(-self.b["vx"], 0.6 * top, "heavy Bob keeps going, slower")
        self.assert_elastic(ma, mb)

        # Her browser keeps that speed (fading back to normal); the server accepts it.
        epoch = self.a["epoch"]
        x, vx = self.a["x"], self.a["vx"]
        for _ in range(20):  # 1 s of gliding at the speed the browser allows
            self.t += 0.05
            vx = -(top + (-vx - top) * math.exp(-g.PHYSICS["overspeedDecay"] * 0.05)) if -vx > top else vx
            x += vx * 0.05
            self.game.handle(self.a["id"], move(self.a, x, 300, vx, 0), self.t, Outbox())
        self.assertEqual(self.a["epoch"], epoch, "no anti-cheat correction for server-given speed")
        self.assertAlmostEqual(self.a["x"], x, delta=0.5)

    def test_overspeed_fades_back_to_the_normal_limit(self):
        top = g.PHYSICS["maxSpeed"]
        self.a.update(boost=2 * top, boost_t=10.0)
        self.assertEqual(self.game.top_speed(self.a, 10.0), 2 * top)
        self.assertLess(self.game.top_speed(self.a, 12.0), top * 1.02)
        self.assertEqual(self.game.top_speed(self.b, 10.0), top, "unbounced players: the normal limit")


if __name__ == "__main__":
    unittest.main()
