---
name: create-verification-skill
description: "Generate or update a project-local verification skill (`verify-surveillance-drone`) that launches, drives, and collects milestone E2E evidence (`docs/evidence/phase-X/`) for this surveillance drone stack (`core/` Rust, `server/` Python gRPC, `web/` SolidJS, optional OVMS, and `drone-sim` / Loiley X69 hardware). Use when creating a verification harness for a roadmap phase or proving UI/API/gRPC/media/flight behavior end to end."
disable-model-invocation: true
---

# Create a Verification Skill (Surveillance Drone Edition)

Every phase in `docs/design/ROADMAP.md` (Phases 1–11) requires scripted, reproducible proof that the real stack works from a user's perspective: launch the services cleanly, exercise features the way an operator does, verify real side effects, and archive proof artifacts under `docs/evidence/phase-X/`.

This skill generates and proves a project-local verification skill (`verify-surveillance-drone`) tailored to this repo's split architecture:
- **`core/`** — Rust backend (`tokio`, `axum`, `tonic`, `sqlx`, `retina`, `media-ffi`, `.mdat`/`.meta` recorder, 25 Hz UDP RC & safety watchdogs)
- **`server/`** — Python ML orchestrator over Linux UDS gRPC (`ML_BACKEND=local_cpu` in dev, `ML_BACKEND=ovms` in prod)
- **`web/`** — SolidJS operator console (`<canvas>` binary `/ws/video`, synced `<svg>` overlays, `ClipPlayer`, Known People, Incidents, Alert Settings, Diagnostics)
- **Hardware vs. Simulator boundary** — `drone-sim` (webcam/MP4 + virtual kinematics) for automated runs vs. physical **Loiley X69 (`x69_lg`)** (`172.16.11.1`) for hardware-in-the-loop phases.

Write the generated skill for the next agent reading it cold mid-task, not for a human tutorial.

---

## 1. Interview the Repo, Not the User

Inspect `docs/design/GOAL.md`, `docs/design/TECH_STACK.md`, `docs/design/ROADMAP.md`, and the current implementation under `core/`, `server/`, `web/`, and `ovms/` before asking the user anything:

- **Active Phase & Surfaces:** Identify which components exist right now and which roadmap phase (`Phase X` / `Phase X.Y`) is being verified:
  - Browser UI (`web/` SolidJS routes, ARIA labels, `<canvas>`, `<svg>`, `<video>`)
  - Backend APIs (`core/` REST `/api/*`, `/health`, `/metrics`, WebSockets `/ws/video`, `/ws/telemetry`, `/ws/control`)
  - ML IPC (`server/` UDS gRPC `/tmp/surveillance-ml*.sock`, optional OVMS `:9000` `/v2/health/ready`)
  - Drone transport (`drone-sim` loopback/virtual kinematics vs. real Loiley X69 UDP `23458` + RTSP `554`)
- **Run Commands:** Discover the exact build/launch commands (`cargo build`, `uv run`, `npm run build` / `vite`, `just up`, `docker compose`). Note required env vars (`DRONE_TYPE`, `ML_BACKEND`, `DATA_DIR`, `UDS_PATH`, `HTTP_PORT`), SQLite migrations, and fixture media (test MP4s, sample faces, printed ArUco clips).
- **Drive Harnesses:** Prefer existing project test harnesses first (Playwright specs in `web/`, `cargo test` integration binaries, `pytest` fixtures, `wiremock`/local webhook receiver, `ffprobe`, `sqlite3`). Only fill gaps with generic Playwright/CDP, `curl`/`websocat`, or `grpcurl` helpers.
- **Observe & Side Effects:** Identify every observable output needed for `docs/evidence/phase-X/`:
  - UI: ARIA snapshot + screenshot + screen recording showing `<canvas>` video and `<svg>` overlays
  - Media/Storage: `.mdat`/`.meta`/`.events.jsonl`/`.jpg` files, `ffprobe` on muxed fMP4, HTTP `206 Partial Content` headers, SQLite rows (`known_people`, `incidents`, `alert_deliveries`)
  - Flight/Timing: 25 Hz RC tick jitter JSON, FSM transition CSV/JSON trace, Wireshark `.pcapng` (Phase 2.2)
  - Faults: structured logs proving `500 ms` ML watchdog hover, RTSP stall reconnect, and `kill -9` supervision recovery
- **Isolate (Mandatory Safety Rule):**
  - Always launch verification instances with **disposable, run-scoped isolation**: ephemeral HTTP port, unique UDS socket (`/tmp/surveillance-ml-verify-<run_id>.sock`), temporary `DATA_DIR` (fresh SQLite DB + `clips/` dir), and `DRONE_TYPE=sim` by default.
  - **Hard hardware safety interlock:** Never auto-drive a physical Loiley X69 (`DRONE_TYPE=x69_lg`) unless the user explicitly requests a live hardware verification run with prop guards/bench safety confirmed. Refuse to share ports, UDS sockets, or SQLite files with an active operator session.

If the current checkout does not compile or boot cleanly, fix or report the exact blocker before generating the verification skill; never encode broken startup commands.

---

## 2. Generate the Verification Skill (`verify-surveillance-drone`)

Create the skill directory at `.agents/skills/verify-surveillance-drone/` (and register it via `save_skill`) containing `SKILL.md` with YAML frontmatter (`name: verify-surveillance-drone` and a specific `description`) and these concrete, zero-placeholder sections:

- **Launch:** Exact commands to start the active stack (`core/`, `server/`, `web/`, and `ovms` when Phase 11+) from an **empty temporary `DATA_DIR`** (including SQLite migrations and fixture seeding). Define **ready** operationally — e.g., `/health` returns `200 OK` with SQLite migrated, UDS gRPC connected, video frames flowing on `/ws/video`, and `web/` serving the UI (not merely TCP port open). Record every spawned PID in a run-scoped `.pids` file.
- **Doctor:** One read-only command (`verify-drone doctor`) that checks:
  - PIDs alive and owned by this verification run
  - Active `DRONE_TYPE` (`sim` vs `x69_lg`) and `ML_BACKEND` (`local_cpu` vs `ovms`)
  - Isolated `DATA_DIR`, UDS socket, and HTTP port match the run manifest
  - `/health` reports all expected components ready (and auth state if enabled)
- **Drive:** Exact recipes using real handles from this repo (ARIA roles/names, `data-testid` attributes, REST routes, WS payloads, UDS gRPC calls). Never rely on fragile pixel coordinates or tab order.
- **Evidence (`docs/evidence/phase-X/`):** Map directly to the **Required Evidence** listed for the active milestone in `docs/design/ROADMAP.md`. Enforce strict proof standards:
  - Exercise the **real user path** (e.g., two-step **Arm & Start Patrol** modal in `web/`, real photo upload / live snapshot enrollment, real HTTP `206` Range scrubbing in `ClipPlayer`) — never internal test-only setters.
  - Capture **action + resulting state + side effects** (e.g., UI screenshot + SQLite query + `.mdat`/`.meta` inspection + RC jitter JSON).
  - Mocks are allowed **only at external production boundaries** (local mock RTSP server for Phase 2.3 reconnect tests, local `wiremock`/HTTP receiver for Phase 8 webhook/Telegram tests, `drone-sim` for offline automated flight).
  - Always write `docs/evidence/phase-X/README.md` summarizing commands run, pass/fail thresholds, and links to every captured file.
- **Cleanup:** Tear down **only PIDs recorded in the run's `.pids` file** (never `pkill` by process name). Remove temporary `DATA_DIR` and UDS sockets, but **never delete `docs/evidence/phase-X/`**.
- **Helpers:** Any helper script (`scripts/verify-drone`) must be executable (`chmod +x`) with exact subcommands (`launch`, `doctor`, `browser`, `api`, `cleanup`) documented directly in `SKILL.md`.

---

## 3. Seed the Feature Map

Create `features/README.md` plus one feature file per user-facing workflow implemented so far (start with the top 3–5 active features from `docs/design/ROADMAP.md`, growing as phases land). Follow the exact contract in [`references/feature-map-example/`](references/feature-map-example/):

- Each feature file has an H1 title, a one-paragraph user-POV summary, and **exactly four H2 sections**:
  1. `Sub-features`
  2. `How to get to it (user POV)`
  3. `Driving it with <harness>` (starting with `Preconditions:`)
  4. `Gotchas`
- Clearly mark **`[SIM]`** vs **`[HARDWARE-X69]`** preconditions where real Loiley X69 flight is required (e.g., Phase 2.2 flag capture, Phase 5 indoor hover/follow validation).
- If a precondition or seed fixture is missing, report a failure and record the reason under `Gotchas` — never weaken a journey just to turn it green.

---

## 4. Prove the Generated Skill End to End

Before finishing, execute the generated `verify-surveillance-drone` skill **end to end at least once**:

1. Run **Launch** from an empty temporary `DATA_DIR`.
2. Run **Doctor** and confirm all active components report healthy.
3. **Drive** at least one mapped feature end to end through the real harness.
4. Capture its proof artifacts into the designated evidence directory.
5. Run **Cleanup** (and also run Cleanup after any failed attempt so no orphan `core/`, `server/`, or Vite processes/ports remain).
6. Verify after Cleanup that:
   - All spawned PIDs are gone and temp UDS/data dirs are removed.
   - All proof artifacts in `docs/evidence/phase-X/` still exist and are non-empty.
7. Explicitly list any **stand-in gaps** (e.g., verified against `drone-sim` rather than physical Loiley X69, or `ML_BACKEND=local_cpu` rather than `ovms` container) so unverified hardware/prod steps remain visible.

---

## 5. Keep the Verification Skill Honest

As each new `Phase X.Y` lands in `docs/design/ROADMAP.md`, update `verify-surveillance-drone` and its `features/` map alongside the feature PR so the harness and feature map never drift behind `core/`, `server/`, or `web/`.
