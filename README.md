# Orb Rush

A tiny real-time multiplayer browser game, built as an experiment to **try out Cloudflare Workers**: specifically, how far you can get with a serverless platform, a stateful game server written in **Python**, and nothing but the free plan.

Players are coloured circles in a shared 4000 × 3000 arena; the camera follows your orb, with a minimap in the corner. Slide around on icy ground, grab the glowing orbs (each one makes you heavier), bump other players, and climb the live scoreboard. But the walls are lined with spikes, and evil triangles roam the arena (small hunters chase you, giant wanderers drift around): touch either and you explode, lose your score, and respawn. Anyone who opens the same room name joins the same game, on desktop or mobile.

> This is a learning project, not a production game. It exists to explore the Cloudflare Workers platform.

## What Cloudflare features this uses

| Feature | What it does here |
|---|---|
| **[Cloudflare Workers](https://developers.cloudflare.com/workers/)** | Serverless entry point. Receives every request and routes players to the right game room. |
| **[Python Workers](https://developers.cloudflare.com/workers/languages/python/)** | The whole server is written in Python ([`src/entry.py`](src/entry.py)), running on Pyodide inside the Workers runtime. Enabled with the `python_workers` compatibility flag. |
| **[Durable Objects](https://developers.cloudflare.com/durable-objects/)** | The core of the multiplayer. Each game room is one `GameRoom` Durable Object: a single, stateful instance that every player in that room connects to, so there is exactly one source of truth per room. |
| **[SQLite-backed Durable Objects](https://developers.cloudflare.com/durable-objects/best-practices/access-durable-objects-storage/)** | The storage backend for the Durable Objects (`new_sqlite_classes` in the config), which is the kind available on the Workers free plan. Used to persist the orb positions. |
| **[WebSocket Hibernation API](https://developers.cloudflare.com/durable-objects/best-practices/websockets/)** | Players connect over WebSockets. With hibernation, an idle room is evicted from memory while the sockets stay open, so it costs (almost) nothing. Each player's state is stored on their socket (`serializeAttachment`), so it survives hibernation. |
| **[Static Assets](https://developers.cloudflare.com/workers/static-assets/)** | Serves the game client ([`public/index.html`](public/index.html)) from the same Worker, so there's no separate hosting. |
| **[Wrangler](https://developers.cloudflare.com/workers/wrangler/)** | Cloudflare's CLI, used for local development (`wrangler dev`) and deployment (`wrangler deploy`). |

## How it works

```
 Browser (player)                   Cloudflare
┌──────────────────┐   HTTPS   ┌──────────────────────────────┐
│ public/index.html│ ────────▶ │ Static Assets  (the page)    │
│  canvas + input  │           └──────────────────────────────┘
│                  │ WebSocket ┌──────────────────────────────┐      ┌───────────────────────────┐
│                  │ ────────▶ │ Worker: Default (Python)     │ ───▶ │ Durable Object: GameRoom  │
└──────────────────┘  /ws?room │  routes /ws?room=NAME to     │      │  one instance per room    │
                               │  that room's Durable Object  │      │  - players (on sockets)   │
                               └──────────────────────────────┘      │  - orbs (SQLite storage)  │
                                                                     │  - broadcasts updates     │
                                                                     └───────────────────────────┘
```

1. The browser loads the page (served by Static Assets) and opens a WebSocket to `/ws?room=NAME&name=PLAYER`.
2. The Worker turns the room name into a Durable Object ID (`idFromName`) and forwards the connection. Everyone asking for the same room name reaches **the same** instance.
3. The `GameRoom` accepts the socket with the Hibernation API, gives the player an ID, colour and spawn point, and sends them the current room state.
4. The ground is **icy**: input applies a force, orbs keep their momentum and glide to a stop. Each browser simulates its own orb (instant response, even on laggy connections) using physics settings the server sends in the `welcome` message, and reports position + velocity about 20 times per second.
5. The server **validates and arbitrates**:
   - **Anti-cheat:** each player has a distance budget that refills at max speed (plus 15% slack) and can save up at most 0.5 s for lag, and a message rate limit (25/s, bursts of 40). Moves beyond the budget are clamped and the player is sent a correction.
   - **Bouncing:** the server detects player-vs-player contact, separates the orbs and exchanges momentum along the hit direction, fully elastically (no speed is lost), then corrects both players.
   - **Weight:** your score makes you heavier (mass 1 + score/10, up to 3): slower to speed up, turn and stop, and bounces use the unequal-mass formula, so heavy orbs send light ones flying, even past top speed for a moment (the anti-cheat allows server-given speed, fading back to normal).
   - **Orb pickups** are decided by the server, so scores can't be faked.
   - **Deaths** too: touching the spiky walls (also when knocked into them) kills. The respawn 1.5 s later is a timed event in the game loop, at a safe spot, with 1 s of spawn protection.
   - **Enemies** are fully server-controlled: 2 + 1 per player (max 12), spawned far from players, each living 20–60 s. Giant wanderers (4× the size) glide between random spots; hunters chase the nearest player, re-aiming every 3 s (browsers steer them in between). Touching one kills.
   - Every server correction bumps that player's **epoch**. Browsers echo their epoch with each move, so moves sent before a correction arrived are ignored and lag can't undo a bounce.
6. Browsers show corrections as a quick glide rather than a snap, and project other players along their velocity between updates.

### Game loop without a timer

A Durable Object alarm firing 20 times a second would use up the free plan's request limit, so the room has an **event-driven game loop** instead:

- **Game clock:** everything happens at a game time (seconds), not "every tick".
- **Paths:** anything that moves on its own is a straight-line path (start point, start time, velocity, end time). Its position at any moment is computed, not stepped, and browsers animate the same paths. Hits between paths are calculated exactly (when two moving circles first touch), so nothing can skip through something between checks.
- **Event queue:** upcoming timed events (respawns, enemy retargets, despawns...) sorted by time.
- **`advance(now)`:** runs every due event in time order and sends the resulting changes as one batched `tick` message. It runs on every incoming message. Moving players send ~20 messages/s; players standing still send a tiny `ping` heartbeat once per second, so the clock keeps running.
- When the room empties, everything on the clock is cleared and the room can sleep.

### Message protocol (JSON over WebSocket)

| Direction | Type | Payload |
|---|---|---|
| client → server | `move` | `x`, `y`, `vx`, `vy`, `epoch` |
| client → server | `ping` | heartbeat, at least once per second while not moving |
| server → client | `tick` | `t` (server time), `changes`: batched `death` / `respawn` / `enemy` changes (an enemy's full state, or `remove`) |
| server → client | `welcome` | your `id`, `world` and `view` size, `physics` settings, all `players`, `orbs` and enemy `entities` |
| server → client | `join` / `leave` | the player / their `id` |
| server → client | `move` | `id`, `x`, `y`, `vx`, `vy`, `epoch`, `bump` (sent back to you only when the server corrected you) |
| server → client | `score` | `id`, new `score`, only the replaced `orbs` (`i`, `x`, `y`) |

## Project structure

```
src/game.py         All game rules in plain Python (no Cloudflare imports): clock, events, paths,
                    movement validation, bouncing, orbs, deaths, enemies. Testable with a fake clock.
src/entry.py        Cloudflare glue: the Worker + GameRoom Durable Object (WebSockets, storage)
tests/test_game.py  Unit tests for game.py (python -m unittest discover -s tests)
public/index.html   Game client: canvas rendering, input, networking (plain JS; browsers need it)
wrangler.jsonc      Worker config: Python flag, static assets, Durable Object binding + migration
package.json        Wrangler as a dev dependency + npm scripts
TASKS.md            Feature wishlist and progress
```

The server logic is Python. The only JavaScript is the browser client, because that's what browsers run.

## Running it yourself

Requirements: [Node.js](https://nodejs.org/) (for Wrangler) and a free [Cloudflare account](https://dash.cloudflare.com/sign-up) for deploying. Python does **not** need to be installed locally; the Workers runtime brings its own.

```bash
npm install          # installs Wrangler
npm run dev          # runs the game locally at http://localhost:8787
```

Open it in two browser tabs with the same room name to see the multiplayer working. The first request after starting can be slow while the Python runtime boots.

Run the game-rule tests (any Python 3.10+, no dependencies):

```bash
python -m unittest discover -s tests -v
```

For testing without enemies getting in the way, start the dev server with `npx wrangler dev --var ENEMIES:off`.

To deploy to your own Cloudflare account:

```bash
npx wrangler login   # one-time: connect Wrangler to your Cloudflare account
npm run deploy       # uploads the Worker; prints your https://orb-rush.<subdomain>.workers.dev URL
```

Redeploying after a change is the same `npm run deploy`. It takes seconds and keeps the same URL.

### Controls

- **Keyboard:** WASD or arrow keys
- **Mouse / touch:** press and hold on the arena; your circle is pushed toward the pointer
- The ground is icy: you keep gliding a long way when you let go (steer against it to brake), and you can bump other players around

## Free plan notes

Everything here runs on the **Workers free plan**, with no payment method needed. If a daily free limit is hit, requests simply fail until the limit resets; nothing is charged. A few choices keep usage low:

- SQLite-backed Durable Objects (the type available on the free plan)
- WebSocket Hibernation, so idle rooms don't accumulate active time
- Client position updates throttled to ~20/s, and only sent while moving
- Max 16 players per room

## Limitations

- No accounts or persistence of scores; scores reset when you reconnect.
- Movement is simulated by each browser and validated by the server (speed budget + rate limit). A cheater can't move faster than the speed limit, but could still steer perfectly within it.
- Players are disconnected (and can rejoin) when a new version is deployed.
