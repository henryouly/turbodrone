# Hardware abstraction traits and workspace

Hardware abstraction traits (`FlightTransport` and `VideoSource`) decouple flight control logic in `drone-core` from concrete backends (`drone-sim` and future `drone-x69`), while the `core/` workspace compiles, lints, and runs the `server` binary cleanly.

## Sub-features

- `flight-transport-trait` verifies `Box<dyn FlightTransport>` object safety, `NotConnected` guard before `connect()`, command send while connected, and clean `disconnect()`.
- `video-source-trait` verifies `Box<dyn VideoSource>` object safety, `NotStarted` guard before `start()`, monotonic `frame_id` delivery, and clean `stop()`.
- `workspace-linkage-hygiene` confirms `drone-core`, `drone-sim`, and `server` pass `cargo test --workspace`, `cargo clippy --workspace --all-targets -- -D warnings`, and `cargo fmt --all -- --check` with zero warnings.
- `server-skeleton-smoke` runs `core/target/debug/server` under the isolated `DATA_DIR` and `DRONE_TYPE=sim` and confirms clean exit `0` with expected default state output.

## How to get to it (user POV)

- Operators launch the `core/` server binary (`core/target/debug/server`) with `DRONE_TYPE=sim` (or `x69_lg` in Phase 2+) and `DATA_DIR`.
- Developers run workspace test, clippy, and format gates from `core/`.

## Driving it with verify-drone

Preconditions:

- `[SIM]` Isolated run initialized and verified (`verify-drone launch` followed by `verify-drone doctor` returning `doctor OK`).

- **Run workspace, trait, lint, and server smoke verification.** Execute `.agents/skills/verify-surveillance-drone/scripts/verify-drone drive hardware-abstraction-traits --evidence-dir docs/evidence/phase-1.1`.
- **Inspect proof artifact.** Verify `docs/evidence/phase-1.1/hardware_abstraction_traits.txt` is non-empty and shows:
  - `drone-core` (`11 passed; 0 failed`, including `tests::flight_transport_trait_is_object_safe` and `tests::video_source_trait_is_object_safe`) and `drone-sim` (`1 passed; 0 failed`).
  - Zero warnings/errors from `cargo clippy --workspace --all-targets -- -D warnings` and `cargo fmt --all -- --check`.
  - `server` binary exiting `0` and printing `surveillance-drone server skeleton (speed_tier=1, tilt=0)`.

## Gotchas

- Rust 1.100+ emits `cargo::unused_workspace_dependencies` and `cargo::unused_dependencies` warnings; keep `core/Cargo.toml` and crate manifests free of unused dependencies so clippy `-D warnings` stays clean.
- `server` is currently a Phase 1.1 CLI skeleton (no HTTP `/health` or WebSockets yet); update `launch`, `doctor`, and this feature map once Phase 1.2 (`SimulatorTransport`) and Phase 1.3 (`axum` WS hub) land.
- `server/` (Python ML) and `web/` (SolidJS) do not exist yet in Phase 1.1 and are stand-in gaps until Phases 1.4 and 3.
