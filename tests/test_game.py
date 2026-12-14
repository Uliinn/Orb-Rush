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


class MovementTests(unittest.TestCase):
    """Slippery movement, anti-cheat and bouncing, with a fake clock."""

    def setUp(self):
        self.game = Game(now=0.0, rng=random.Random(2))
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
        for i in range(300):  # 300 messages at the same instant, 5 px each
            self.game.handle(self.a["id"], move(self.a, x0 + (i + 1) * 5, 300, epoch=0), self.t, out)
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


if __name__ == "__main__":
    unittest.main()
