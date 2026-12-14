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

- [x] **Score makes your orb heavier** (2026-12-14, tested locally)
  - `mass = min(3, 1 + score / 10)`. The rule lives in `PHYSICS` (`massPerScore`, `massMax`), so the server and browser use the same formula; the server only uses its own score, so it can't be faked.
  - **Cap 3 instead of 4, on purpose:** on ice, a mass-4 orb needs ~410 px to brake from top speed, more than the ~300 px you can see ahead, so it would slide into spikes it couldn't see. Mass 3 brakes in ~310 px. One number to change if you want 4.
  - Browser: input acceleration and drag are divided by mass; top speed unchanged. Mass 3 takes ~2.3 s to reach top speed and coasts at half speed after ~5 s.
  - Bounces: unequal-mass elastic formula (momentum and energy kept, tested). The push-apart is also split by mass, so a heavy orb barely moves. A mass-3 orb hitting a resting light one sends it off at 1.5× top speed.
  - Faster than top speed after a bounce: the server remembers the speed it gave you, and both the anti-cheat (distance budget + velocity cap) and the browser's speed cap allow it, fading back to normal (`overspeedDecay` 2/s, same formula on both sides). Tested: a light orb gliding off at 525 px/s is never corrected.
  - Look: a dark inner ring that thickens with mass. The orb (and its hit area) keeps its size, on purpose: bigger would make high scorers easier for enemies to hit (a double penalty) and change spike and orb reach.
  - Tested: 5 new unit tests (51 total) and all integration tests on the real runtime (one run had a real weighted bounce: Bob 1.4 vs Alice 1.1, Alice flew off at 392 px/s, exactly as calculated).
  - Limitation: the server checks speed, not acceleration, so a hacked browser could ignore its own weight when steering (bounces still use the server's mass).
  - Original spec:
    - Your orb's weight (mass) grows with your score, for example `mass = 1 + score / 10`, capped at about 4 so it never becomes unplayable.
    - **Heavier means:**
      - Harder to speed up and to turn: acceleration from input is divided by mass.
      - Harder to slow down: drag is divided by mass, so heavy orbs glide further on the ice.
      - Top speed stays the same; heavy orbs just take longer to reach it and to stop.
    - **Bounces (elastic, see *Player bouncing: fully elastic*):** switch from the equal-mass formula to the unequal-mass elastic formula. A heavy orb barely moves when a light one hits it, and it sends the light orb flying, maybe into the spikes.
      - Total momentum and energy are kept (fully elastic), as now.
      - A light orb hit by a heavy one may briefly go faster than top speed. Allow that, and make sure the anti-cheat check and the browser's speed cap accept speeds set by the server after a bounce.
    - The server calculates mass from the score it already tracks, so it can't be faked. The browser uses the same formula for its own orb.
    - Dying resets the score to 0, so you become light again. This gives a nice risk-versus-reward balance.
    - Show the weight somehow, for example a thicker outline or a slightly bigger orb as mass grows. If the orb gets bigger, its hit area grows too, so decide on purpose.

- [x] **Giant Wanderers** (2026-12-14, tested locally, not deployed yet)
  - `ENEMY_R = {"hunter": 14, "wanderer": 56}`: each enemy stores its own radius `r`, used for hit checks (`first_contact()` and touching) and sent to browsers in the enemy state.
  - Drawing scales everything by `r / 14`: triangle, red edge, red X and the hunter's dot, so a giant is the same design at 4×. The minimap squares scale too.
  - Spawning uses the size: the 400 px (ideally 600 px) gap is measured to the enemy's edge, the type is picked before the spot, giants spawn and wander fully inside the walls, and respawns keep 300 px from an enemy's edge.
  - Wanderers slowed 120 → 100 px/s to make up for being easier to hit.
  - Tested: 2 new unit tests (47 total: reach exactly 16 + 56 px; 200 giant spawn spots all ≥400 px from the player at the edge and inside the walls) and the enemy integration test on the real runtime.
  - Original spec:
    - Make Wanderers (the red X triangles) 4× the size of Hunters: radius 14 → 56 px, for both drawing and the hit area.
    - Give each enemy type its own radius instead of one shared `ENEMY_R`.
    - Scale the red X and the red edge thickness so they still look right.
    - Spawn rules must use the bigger size: keep Wanderers far enough from players and fully inside the walls.
    - Maybe make them a bit slower to make up for being easier to hit.

- [x] **Icier floor** (2026-12-14, tested locally, not deployed yet)
  - `PHYSICS`: maxSpeed 350, accel 500, friction 0.4, stopSpeed 4 (the suggested values).
  - Simulated feel: 0 → top speed in ~0.8 s; half speed ~1.7 s after letting go; coasting from top speed glides ~860 px; braking actively stops in ~100 px / 0.6 s. At top speed you see ~300 px ahead, so walls stay avoidable if you brake.
  - Anti-cheat follows `maxSpeed` automatically (distance budget now ~201 px, velocity cap 402 px/s). Tested: speed hack moved 234 px of 1500, teleport 201 px, honest gliding never corrected.
  - Hunters 160 → 200 px/s: at 160 they were trivial to outrun at 350. Running straight at one, you need to turn back ~300 px away. Wanderers stay at 120 (see **Giant Wanderers**).
  - Elastic bounces now hand over up to 350 px/s, and the hit orb glides far, so bumping someone towards the spikes is a real move.
  - Updated two unit tests whose fixed numbers assumed the old speeds; all 45 pass, plus the movement and death integration tests.
  - Original spec:
    - Make it really feel like ice: much lower friction and a higher top speed.
    - Starting point for tuning (in `PHYSICS`, [src/game.py](src/game.py)):
      - `friction` 1.5 → about 0.4. Today an orb loses half its speed in about 0.5 s after you let go; with 0.4 that becomes about 1.7 s.
      - `maxSpeed` 220 → about 350 px/s.
      - `accel` 700 → about 500, so starting and turning also feel slidey.
      - `stopSpeed` 8 → about 4, so orbs creep to a stop instead of halting.
    - The anti-cheat speed limit is based on `maxSpeed`, so check it follows the new value automatically.
    - Recheck the enemy speeds (Hunter 160, Wanderer 120). Players should still be able to escape, but with a lot of sliding.
    - Spiky walls become much more dangerous on ice. Check the game is still fun, not frustrating.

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
