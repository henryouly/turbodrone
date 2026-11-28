# Surveillance Drone Feature Map (Example)

This feature map is the maintained verification source for `verify-surveillance-drone`.

## Rules

- Treat every command as literal. Keep quoted names, routes, and flags unchanged.
- Always run automated journeys with `DRONE_TYPE=sim` unless the user explicitly authorizes a live Loiley X69 hardware session (`DRONE_TYPE=x69_lg`).
- Run browser actions through `verify-drone browser`.
- Run API/WS/DB checks through `verify-drone api` and `verify-drone db`.
- Run `verify-drone cleanup` after every run (pass or fail). Cleanup removes temp `DATA_DIR` and spawned PIDs, never `docs/evidence/phase-X/`.

## Proof and skip reporting

- Capture the user action, resulting UI state, and backend side effects (SQLite rows, `.mdat`/`.meta` files, RC telemetry/jitter, alert receipts), not just a final screenshot.
- UI proof includes an ARIA snapshot and screenshot (or screen recording) with the app header, active FSM mode, and `frame_id` / overlay visible.
- Media proof includes `ffprobe` or `.meta` index output and HTTP `206 Partial Content` confirmation for playback.
- Record the feature ID, active `DRONE_TYPE` (`sim` vs `x69_lg`), and `ML_BACKEND` (`local_cpu` vs `ovms`) in `docs/evidence/phase-X/README.md`.
- Report any unreachable path with the attempted command and unmet precondition. Never report a `[HARDWARE-X69]` step as verified via `drone-sim`.

## Feature entry contract

Each feature file starts with an H1 title and one paragraph describing the user-visible behavior. It then uses exactly four H2 sections in this order:

1. `Sub-features` lists short IDs with one line for each behavior.
2. `How to get to it (user POV)` lists every user entry point.
3. `Driving it with <harness>` starts with `Preconditions:` and uses labeled bullets pairing each user action with an exact command and observable result.
4. `Gotchas` lists traps that can waste or invalidate a verification run.

## Features

- [Known people enrollment](./known-people-enrollment.md) covers photo upload, live snapshot capture, persistence across restart, `ReloadGallery`, and green/red identity overlays (Phase 4).
- [Patrol and autonomous follow](./patrol-and-follow.md) covers two-step arming, hover-and-scan patrol, known-person ignore, sticky unknown follow, target loss search, and instant manual override (Phase 5).
- [Incident playback and triage](./incident-playback-and-triage.md) covers `.mdat`/`.meta` fMP4 playback with HTTP `206` seeking, synced `.events.jsonl` overlays, triage notes, enroll-from-incident, and cascading delete (Phases 7 & 9).
