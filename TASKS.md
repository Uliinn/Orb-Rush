# Orb Rush: Tasks

Feature wishlist and progress tracker for Orb Rush.

**How this file works**
- Add new features under **To do** as `- [ ] Short title`, with optional details indented below it.
- When a feature is being worked on, it moves to **In progress**.
- When it's finished, tested and deployed, it's ticked (`- [x]`), dated, and moved to **Done**.
- Everything must stay on the Cloudflare **free plan**. Anything that would cost money gets flagged before it's built.

---

## To do

_Nothing waiting._

## In progress

_Nothing right now._

## Done

- [x] **Enemy triangles (NPCs)** (2026-12-14, tested locally, not deployed yet)
  - Black triangles with red edges, pointing where they move. **Hunter** (red dot, 160 px/s) chases the nearest player and picks again every 3 s; **Wanderer** (red X, 120 px/s) roams between random spots.
  - Touching one kills (same explosion and respawn as the spikes). Spawn protection still applies.
  - Count: 2 + 1 per player, up to 12, alternating types; one spawns per second until the count is reached. Spawn ≥400 px from every player, off-screen when possible (≥600 px). Each lives 20–60 s, then shrinks away and is replaced.
  - Server-controlled, built on the game loop: each enemy is a path plus events (spawn, despawn, retarget, arrive). Hits are checked with `first_contact()` between events, so nothing passes through a player.
  - Hunters: the path is "chase player X at speed V". Browsers steer them locally; the server re-aims and sends a correction every 3 s, and right away when their target dies or leaves.
  - Respawns and new players avoid spots near enemies. Enemies show on the minimap as red squares.
  - Tested: 11 unit tests (45 total) and an integration test on the real runtime (3 enemies for 1 player, all spawned ≥1900 px away, a player standing still was caught after ~15 s).
  - Dev-only switch: `npx wrangler dev --var ENEMIES:off` turns enemies off (used by the movement/death integration tests).
  - Original spec:
    - Evil triangles: black fill with red edges, pointing in the direction they move.
    - **Two types:**
      - **Hunter** (red dot in the middle): moves towards the nearest player. It picks its target again every 3 seconds, so it can switch to a closer player, but not constantly. With no players around, it wanders like a Wanderer.
      - **Wanderer** (red X in the middle): moves to a random spot on the map, then picks a new random spot, and repeats.
    - Touching a triangle kills the player (uses **Dying and respawning**, including the explosion).
    - Speed: slower than the players' max speed (for example Hunter about 160 px/s, Wanderer about 120 px/s), so you can always escape by moving well.
    - **Spawning:** random positions, but not too close to any player (for example at least 400 px away, ideally off-screen), so nobody dies from a surprise spawn.
    - **Lifetime:** each triangle lives a random 20–60 seconds, then fades or shrinks away. New ones spawn to replace them.
    - **Max count:** at most 12 triangles at once, about half of each type. Scale down when few players are online (for example 2 + 1 per player, up to 12).
    - The server controls the triangles (position, target, lifetime) so every player sees the same enemies. Clients only draw them and smooth their movement between updates.
    - Built on **Server game loop**: triangles are paths plus events (retarget, new spot, despawn, spawn), not stepped by a timer.
    - Hunters follow a moving player, so their path is "chase player X at speed V". Browsers steer them towards that player locally, and the server sends a correction whenever it retargets. (Moved here from **Server game loop**.)
    - Use `first_contact()` in `src/game.py` for triangle-hits-player checks, so nothing can pass through a player between checks.

- [x] **Dying and respawning** (2026-12-14, tested locally, not deployed yet)
  - Spiky walls: spikes stick 14 px into the arena (`SPIKE` in `src/game.py`); touching a spike tip kills. Drawn along every edge.
  - The server decides deaths, including players knocked into the spikes by a bounce.
  - Death: score resets to 0, everyone sees a particle explosion in the orb's colour (~0.5 s), and you see "You died! Score was X · respawning in …".
  - Respawn is a timed event in the game loop, 1.5 s later, at a safe spot (≥150 px from walls, ≥120 px from other players). Dead browsers ping 4×/s so the respawn isn't delayed by the heartbeat.
  - Spawn protection 1 s (on join and on respawn): the orb blinks and can't die.
  - Tested with 7 unit tests and on the real runtime (respawned 1.52 s after dying).
  - Limitation: a hacked browser could refuse to keep gliding after a bounce and so dodge spikes it was pushed towards. The server decides every death, but it doesn't simulate players' physics.

- [x] **Bigger world with a following camera** (2026-12-14, tested locally, not deployed yet)
  - World 4000 × 3000; each player sees an 800 × 600 view (`WORLD` / `VIEW` in `src/game.py`, sent to browsers).
  - Camera follows your orb and keeps it centred even at the walls; outside the world is drawn darker, with a visible edge line.
  - Grid scrolls with the camera; only visible grid lines, orbs and players are drawn.
  - Hold-to-move converts screen → world every frame, so holding still works while the camera moves.
  - 200 orbs (same density as before). Score messages now send only the replaced orbs (~40 bytes instead of ~4 KB). Rooms with orbs saved by the old version get a fresh set.
  - Players spawn at least 100 px from the walls.
  - Minimap (bottom right): world edges, your view, faint orbs, players (you in white).

- [x] **Player bouncing: fully elastic** (2026-12-14, tested locally, not deployed yet)
  - `RESTITUTION = 1.0`: no kinetic energy is lost. Tested: a top-speed orb hitting a resting one hands over all 220 px/s and stops dead; a glancing hit between two moving orbs keeps the total energy exactly.
  - Side effect: after a glancing hit an orb can briefly exceed max speed; the browser caps it again on the next frame.

- [x] **Server game loop (event-driven, free-plan friendly)** (2026-12-14, tested locally, not deployed yet)
  - All game rules moved into `src/game.py` (plain Python, no Cloudflare imports); `src/entry.py` is now only the WebSocket/storage glue.
  - Game clock, straight-line `Path`s, an `EventQueue`, and `advance(now)`, which runs every due event in time order (each at its own game time) and batches all changes into one `tick` message. Runs on every accepted message.
  - Browsers that aren't moving send a `ping` heartbeat once per second, so the clock keeps running without any timer or alarm. When the room empties, everything on the clock is cleared.
  - `first_contact()` calculates exactly when two moving circles first touch, so fast things can't skip through players between checks (ready for enemies and walls).
  - Browser: syncs to the server clock, sends the heartbeat, handles `tick` batches, and can evaluate paths (`pathAt`).
  - 21 unit tests with a fake clock in `tests/test_game.py` (`python -m unittest discover -s tests`), plus the integration tests against the real runtime.
  - Budget: a room stays awake while players are connected (the free plan covers roughly 28 room-hours of active time per day). Check usage in the Cloudflare dashboard after deploying.
- [x] **Slippery ground (momentum movement)** (2026-12-14, tested locally, not deployed yet)
  - Input applies a force; velocity is capped at 220 px/s; low friction (1.5/s) means about 150 px of glide after letting go. Reaches top speed in about 0.4 s.
  - Keyboard and mouse/touch both apply the same force. Pointer mode eases off near your finger so the orb settles there instead of circling.
  - Walls: stop dead (`wallBounce = 0`), until they become spikes.
  - All tuning values live in Python (`PHYSICS` in `src/game.py`) and are sent to the browser when a player joins.
  - Other players are projected along their velocity between updates, so their glides look smooth.
- [x] **Player bouncing** (2026-12-14, tested locally, not deployed yet)
  - The server detects contact, pushes the orbs apart (never overlapping) and exchanges momentum along the hit direction (equal masses, restitution 0.9). Tested: a top-speed orb hitting a resting one hands over ~95% of its speed.
  - Both players get corrected by the server, plus a small ring effect. Corrections are shown as a quick glide, not a snap, which smooths over lag.
  - A per-player "epoch" counter means moves sent before a bounce arrived are ignored, so lag can't undo a bounce.
  - Since made fully elastic (see **Player bouncing: fully elastic**).
- [x] **Stronger server movement check (anti-cheat)** (2026-12-14, tested locally, not deployed yet)
  - Distance budget per player: refills at max speed × 1.15 per second and can save up at most 0.5 s (~126 px) for lag. Replaces the old per-message `MAX_STEP`.
  - Rate limit: 25 messages/s, bursts up to 40; extras are dropped.
  - Tested: a 300-message speed hack moved ~145 px instead of 1500; a 2000 px teleport moved 127 px; honest top-speed gliding was never corrected.
  - Not done (marked "maybe later"): counting violations and kicking repeat cheaters.

- [x] **Core game**: shared arena, coloured players, collectable orbs, live scoreboard (2026-12-14)
- [x] **Rooms**: separate games via `?room=NAME`, one Durable Object per room (2026-12-14)
- [x] **Controls**: keyboard (WASD / arrows) and mouse/touch hold-to-move (2026-12-14)
- [x] **Server-side checks**: anti-teleport step limit, server-decided orb pickups (2026-12-14)
- [x] **Deployed** to Cloudflare Workers on the free plan (2026-12-14)
- [x] **Public GitHub repo** with README (2026-12-14)

---

## Ideas (not committed to)

Suggestions to pick from. Move any you like into **To do**.

- Round timer with a winner announcement and automatic restart
- Persistent high-score table per room (Durable Object SQLite storage)
- Power-ups (speed boost, magnet, bigger pickup radius)
- Special orbs worth more points, or moving orbs
- Lobby page listing active rooms and player counts
- In-game chat or quick emotes
- Sound effects and pickup animations
- Spectator mode
- Mobile polish: full-screen mode, on-screen joystick
- Reconnect automatically after a dropped connection (useful on train wifi!)
