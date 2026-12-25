# BAZA TEST RANGE 1.0 — Winter Release

Multiplayer backend and Render deployment files for the standalone Three.js game.

## Features
- Release menu: Play / Online.
- Public room browser, private rooms by invite code.
- Up to 16 players per room; HTTP polling (no WebSocket).
- SQLite room storage on Render persistent disk.
- Winter snow, Christmas tree, New Year lighting, redesigned HUD.

## Render
Build: `pip install -r requirements.txt`
Start: `uvicorn server:app --host 0.0.0.0 --port $PORT`
Health check: `/api/health`

The game client (`index.html`) must be in the repository root for the full release to run.
