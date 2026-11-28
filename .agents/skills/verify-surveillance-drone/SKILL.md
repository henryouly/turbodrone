---
name: verify-surveillance-drone
description: "Launch, health-check, drive, and collect reproducible verification evidence (`docs/evidence/phase-X/`) for the surveillance drone stack (`core/` Rust + `drone-sim` + `web/` SolidJS; growing across `server/` Python ML and `ovms/` as roadmap phases land). Defaults to isolated `DRONE_TYPE=sim` runs."
disable-model-invocation: true
---

# Verify Surveillance Drone

Scripted, reproducible verification harness for the surveillance drone codebase. Covers **Phase 1** (`core/` Rust workspace with `drone-core`, `drone-sim` MP4/webcam/synthetic sources, `axum` HTTP/WebSocket hub, and `web/` SolidJS operator console). Extend this skill and `features/` alongside each subsequent `Phase X.Y` PR.

All commands assume the repository root (`/home/antigravity/henryouly/turbodrone`) and use:

```bash
.agents/skills/verify-surveillance-drone/scripts/verify-drone <subcommand>
```

## Safety & Isolation Rules

- **Default mode:** `DRONE_TYPE=sim`. Never pass `DRONE_TYPE=x69_lg` unless the user explicitly authorizes a live Loiley X69 hardware verification run (`ALLOW_HARDWARE_X69=1` + bench/prop-guard safety confirmed).
- **Run-scoped isolation:** `launch` allocates an ephemeral `127.0.0.1` HTTP port, creates a disposable `/tmp/verify-surveillance-drone-<run_id>/data/` (`DATA_DIR`), writes `run.env`, and records spawned PIDs in `.pids`. Never share `DATA_DIR` or ports with an active operator session.
- **PID-scoped cleanup:** `cleanup` terminates only PIDs recorded in `.pids` (never `pkill` by process name), deletes `/tmp/verify-surveillance-drone-<run_id>/`, and **never** deletes `docs/evidence/`.

## Launch

Build `core/` and `web/`, launch `core/target/debug/server` in `DRONE_TYPE=sim` + `SIM_VIDEO_MODE=mp4` (`tests/fixtures/sim_test_10s.mp4`) serving `STATIC_DIR=web/dist` on an ephemeral loopback port, and wait for operational readiness:

```bash
.agents/skills/verify-surveillance-drone/scripts/verify-drone launch
```

- **Operational readiness:** `GET /health` returns `200 OK` with `status == "ok"`, `connected == true`, `video_running == true`, and `frame_id >= 5` (proving live MP4 decode + `turbojpeg` encode + 25 Hz control loop).

## Doctor

Read-only health check for the active verification run:

```bash
.agents/skills/verify-surveillance-drone/scripts/verify-drone doctor
```

Checks:
1. Active run manifest (`run.env`) exists and `DATA_DIR` is isolated under `/tmp/`.
2. Every PID recorded in `.pids` is alive.
3. `GET /health` returns `200 OK` with `connected == true`, `video_running == true`, and `frame_id >= 1`.
4. `GET /` serves the built `web/` SolidJS console (`Surveillance Drone Console`).

## Drive

Run the full Phase 1 verification suite (Rust tests + clippy + fmt, SolidJS `vitest` + `tsc`, Playwright headless Chrome E2E + MP4 demo recording, and the 60-second continuous FPS/latency/E-Stop benchmark):

```bash
.agents/skills/verify-surveillance-drone/scripts/verify-drone drive phase1-e2e --evidence-dir docs/evidence/phase-1
```

Inspect live endpoints with `api`:

```bash
.agents/skills/verify-surveillance-drone/scripts/verify-drone api GET /health
.agents/skills/verify-surveillance-drone/scripts/verify-drone api GET /api/metrics
```

## Evidence (`docs/evidence/phase-1/`)

Maps directly to **Phase 1 E2E Verification & Required Evidence** in `docs/design/ROADMAP.md`:
- `test_results.txt` — full output of `cargo test --workspace`, `cargo clippy --workspace --all-targets -- -D warnings`, `cargo fmt --all -- --check`, `vitest`, `tsc --noEmit`, and `web/e2e/phase1.spec.ts`.
- `sim_latency_fps.json` — 60-second continuous control session summary proving `25–30 FPS` rendered on `<canvas>`, `< 60 ms` local latency, `<= 40 ms` E-Stop, and `0` console/page errors or WS disconnects.
- `phase1_console_demo.mp4` — H.264 MP4 recording of the live SolidJS console showing `<canvas>` video, HUD axis/tilt response to keyboard input, and `Space` E-Stop activation.
- `README.md` — sign-off summary linking all captured files and listing stand-in gaps.

## Cleanup

Always run after both passing and failing runs:

```bash
.agents/skills/verify-surveillance-drone/scripts/verify-drone cleanup
```

## Helpers

- `scripts/verify-drone` (`chmod +x`) — `launch`, `doctor`, `api`, `drive`, `cleanup`
- `scripts/bench-60s.mjs` (`chmod +x`) — 60-second Playwright + `/api/metrics` continuous control & FPS/latency benchmark
