---
name: verify-surveillance-drone
description: "Launch, health-check, drive, and collect reproducible verification evidence (`docs/evidence/phase-X/`) for the surveillance drone stack (`core/` Rust workspace; growing across `server/`, `web/`, and `ovms/` as roadmap phases land). Defaults to isolated `DRONE_TYPE=sim` runs."
disable-model-invocation: true
---

# Verify Surveillance Drone

Scripted, reproducible verification harness for the surveillance drone codebase. Currently covers **Phase 1.1** (`core/` Rust workspace: `drone-core`, `drone-sim`, `server` skeleton). Extend this skill and `features/` alongside each subsequent `Phase X.Y` PR.

All commands below assume the repository root (`/home/antigravity/henryouly/turbodrone`) and use the executable helper:

```bash
.agents/skills/verify-surveillance-drone/scripts/verify-drone <subcommand>
```

## Safety & Isolation Rules

- **Default mode:** `DRONE_TYPE=sim`. Never pass `DRONE_TYPE=x69_lg` unless the user explicitly authorizes a live Loiley X69 hardware verification run with bench/prop-guard safety confirmed.
- **Run-scoped isolation:** `launch` creates a disposable run directory under `/tmp/verify-surveillance-drone-<run_id>/` containing an empty `data/` (`DATA_DIR`), `run.env` manifest, and `.pids` file. Never share `DATA_DIR`, ports, or UDS sockets with an active operator session.
- **PID-scoped cleanup:** `cleanup` terminates only PIDs listed in `.pids` (never `pkill` by process name), deletes `/tmp/verify-surveillance-drone-<run_id>/`, and **never** deletes `docs/evidence/`.

## Launch

Build the active Rust workspace (`core/`) and initialize an isolated verification run from an empty temporary `DATA_DIR`:

```bash
.agents/skills/verify-surveillance-drone/scripts/verify-drone launch
```

- Refuses to proceed if `DRONE_TYPE` is set to `x69_lg` without `ALLOW_HARDWARE_X69=1`.
- Creates `/tmp/verify-surveillance-drone-<run_id>/data/` (empty `DATA_DIR`), writes `run.env` and `.pids`, and symlinks `/tmp/verify-surveillance-drone-current` to the active run directory.
- Runs `cargo build --workspace` in `core/` and confirms `core/target/debug/server` exists.
- **Operational readiness (Phase 1.1):** workspace builds cleanly, `core/target/debug/server` is executable, `DATA_DIR` exists and is empty, and `DRONE_TYPE=sim` is recorded in `run.env`.

## Doctor

Read-only health check for the active verification run:

```bash
.agents/skills/verify-surveillance-drone/scripts/verify-drone doctor
```

Checks:
1. Active run manifest (`run.env`) exists and `DATA_DIR` is an isolated temporary directory under `/tmp/`.
2. `DRONE_TYPE` is `sim` (or explicitly authorized `x69_lg`).
3. Every PID listed in `.pids` (if any long-lived services are running) is alive.
4. `rustc`, `cargo`, `clippy`, `rustfmt`, and the built `core/target/debug/server` binary are present and executable.

Run `doctor` before the first `drive` and after any unexpected failure.

## Drive

Drive mapped features from [`features/README.md`](features/README.md) through the helper script:

```bash
# Drive individual Phase 1.1 features
.agents/skills/verify-surveillance-drone/scripts/verify-drone drive core-flight-controls --evidence-dir docs/evidence/phase-1.1
.agents/skills/verify-surveillance-drone/scripts/verify-drone drive hardware-abstraction-traits --evidence-dir docs/evidence/phase-1.1

# Or run all active Phase 1.1 features + lint/format gates
.agents/skills/verify-surveillance-drone/scripts/verify-drone drive all --evidence-dir docs/evidence/phase-1.1
```

Each `drive` command executes the real Rust test targets, clippy (`-D warnings`), `rustfmt --check`, and the compiled `server` binary against the isolated `DATA_DIR`, writing raw command outputs into the target `--evidence-dir`.

## Evidence (`docs/evidence/phase-X/`)

- Phase 1.1 sub-phase evidence writes to `docs/evidence/phase-1.1/` (separate from the full Phase 1 milestone E2E evidence directory `docs/evidence/phase-1/`, which requires Phases 1.2–1.4).
- Required files for a Phase 1.1 run:
  - `core_flight_controls.txt` — `cargo test -p drone-core control::tests` output proving `NaN`/`±Inf`/out-of-range clamping, deadzone zeroing, roll/pitch-only speed tier scaling, `{0, 1, 2}` tilt/speed bounds, and E-Stop neutral enforcement.
  - `hardware_abstraction_traits.txt` — `cargo test --workspace` (including `Box<dyn FlightTransport>` and `Box<dyn VideoSource>` object-safety tests and `drone-sim` linkage) + `cargo clippy --workspace --all-targets -- -D warnings` + `cargo fmt --all -- --check` + `server` binary smoke output.
  - `README.md` — concise summary recording `run_id`, `DRONE_TYPE`, commands run, pass/fail status, stand-in gaps, and links to every captured file.

## Cleanup

Tear down the active verification run (always run after both passing and failing runs):

```bash
.agents/skills/verify-surveillance-drone/scripts/verify-drone cleanup
```

- Sends `TERM` (then `KILL` if needed) only to PIDs recorded in `.pids`.
- Removes `/tmp/verify-surveillance-drone-<run_id>/` and `/tmp/verify-surveillance-drone-current`.
- Preserves all artifacts under `docs/evidence/`.

## Helpers

- `scripts/verify-drone` (`chmod +x`) supports:
  - `launch` — build `core/` and create an isolated run directory + manifest
  - `doctor` — read-only health check on run manifest, `DRONE_TYPE`, PIDs, and binaries
  - `drive <core-flight-controls|hardware-abstraction-traits|all> [--evidence-dir <path>]` — execute mapped verification checks and save raw outputs
  - `cleanup` — PID-scoped teardown and temp `DATA_DIR` removal without touching `docs/evidence/`
