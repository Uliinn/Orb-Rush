# Orb Rush: Tasks

Feature wishlist and progress tracker for Orb Rush.

**How this file works**
- Add new features under **To do** as `- [ ] Short title`, with optional details indented below it.
- When a feature is being worked on, it moves to **In progress**.
- When it's finished, tested and deployed, it's ticked (`- [x]`), dated, and moved to **Done**.
- Everything must stay on the Cloudflare **free plan**. Anything that would cost money gets flagged before it's built.

---

> **⏸ Development paused (2026-12-14) until further notice.**
> **Next up, in this order:**
> 1. **Player bouncing: fully elastic** (small change, see To do)
> 2. **Bigger world with a following camera**
> 3. **Dying and respawning**
> 4. **Enemy triangles (NPCs)**, built on the finished **Server game loop**
>
> Nothing is half-done: every finished task is committed locally. Nothing is pushed to GitHub or deployed yet; the live game still runs the first version.

## To do

- [ ] **Player bouncing: fully elastic**
  - Bounces between players should be fully elastic: no speed is lost in a collision (restitution 1.0 instead of today's 0.9).
  - Equal masses, so a head-on hit on a resting orb hands over 100% of the speed and the hitter stops dead.
  - Change `RESTITUTION` in `src/game.py`, update the bounce test in `tests/test_game.py`.
- [ ] **Bigger world with a following camera**
  - Make the world bigger than the screen (currently 800 × 600, new size 4000 × 3000, which is 5× wider and 5× taller).
  - Each player sees only a rectangle (viewport) of the world, about the size of today's arena.
  - The camera follows your own orb, so it always stays in the centre of the screen.
  - Keep the orb centred even near the edges, so the area past the spiky wall is visible (show it as a darker area).
  - Mouse/touch hold-to-move must convert screen position to world position using the camera offset.
  - Add more orbs so a bigger world doesn't feel empty (scale `ORB_COUNT` with the area).
  - The grid background helps show that you're moving. Make sure it scrolls with the camera.
  - Nice to have: a small minimap in a corner showing all players and the world edges.
  - Server: update `WORLD` size and spawn positions. The server can keep sending every player's position (max 16 players, so it's cheap and stays on the free plan).
- [ ] **Dying and respawning**
  - Players can die. When they do, their score resets to 0 and they respawn at a random safe spot.
  - **Cause of death: spiky walls.** The world edges are lined with spikes. Touching a wall kills you.
    - Draw the spikes along every edge so it's obvious they're deadly.
    - Combined with slippery ground and bouncing, players can glide into the walls by mistake or be knocked into them.
    - The server checks wall contact (orb touches the edge), instead of clamping the position inside the arena as it does now.
    - This answers the open edge questions in **Slippery ground** and **Bigger world**: walls kill rather than stop or bounce.
  - The server decides deaths, not the browser, so it can't be faked or avoided.
  - **Explosion effect:** when an orb dies, it bursts into small particles in its colour that fly outwards and fade over about half a second. Everyone nearby sees it.
  - Short respawn delay (about 1–2 s), maybe with a "You died, score was X" message.
  - Brief spawn protection (about 1 s, orb blinks) so you can't die again right away.
- [ ] **Enemy triangles (NPCs)**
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

## In progress

_Nothing in progress (paused)._

## Done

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
  - **Follow-up requested:** make it fully elastic, see **Player bouncing: fully elastic** in To do.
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
