# Surveillance Drone Feature Map

This feature map is the maintained verification source for `verify-surveillance-drone`.

## Rules

- Treat every command as literal. Keep quoted names, crate names, and flags unchanged.
- Always run automated journeys with `DRONE_TYPE=sim` unless the user explicitly authorizes a live Loiley X69 hardware session (`DRONE_TYPE=x69_lg` + `ALLOW_HARDWARE_X69=1`).
- Run verification through `.agents/skills/verify-surveillance-drone/scripts/verify-drone`.
- Run `verify-drone cleanup` after every run (pass or fail). Cleanup removes temp `DATA_DIR` and spawned PIDs, never `docs/evidence/`.

## Proof and skip reporting

- Capture the exact command run, full stdout/stderr output, and resulting state — never self-reports or "it compiles" proxies.
- Record the `run_id`, active `DRONE_TYPE` (`sim` vs `x69_lg`), `ML_BACKEND`, and explicit stand-in gaps in `docs/evidence/phase-X/README.md`.
- Report any unreachable path with the attempted command and unmet precondition. Never report a `[HARDWARE-X69]` step as verified via `drone-sim`.

## Feature entry contract

Each feature file starts with an H1 title and one paragraph describing the user-visible behavior. It then uses exactly four H2 sections in this order:

1. `Sub-features` lists short IDs with one line for each behavior.
2. `How to get to it (user POV)` lists every user or developer entry point.
3. `Driving it with verify-drone` starts with `Preconditions:` and uses labeled bullets pairing each action with an exact command and observable result.
4. `Gotchas` lists traps that can waste or invalidate a verification run.

## Features

- [Core flight controls](./core-flight-controls.md) covers normalized `StickAxes` clamping and `NaN`/`±Inf` sanitization, deadzones, roll/pitch-only `SpeedTier` scaling, bounded `CameraTiltState` `{0, 1, 2}`, and `FlightCommand::emergency_stop()` neutral enforcement (Phase 1.1).
- [Hardware abstraction traits and workspace](./hardware-abstraction-traits.md) covers `FlightTransport` and `VideoSource` async trait object safety, `drone-sim` linkage, workspace clippy/fmt hygiene, and `server` binary smoke execution (Phase 1.1).
- [Phase 1 simulator and operator console](./phase1-simulator-console.md) covers 720p MP4 `drone-sim` streaming, `/ws/video` dropping queue, SolidJS `<canvas>` playback, keyboard/gamepad controls, `Space` E-Stop (`<= 40 ms`), and 60-second FPS/latency stability (Phases 1.2–1.4).
- [Loiley X69 hardware, HEVC RTSP, and safety watchdogs](./x69-hardware-and-safety.md) covers `drone-x69` 25 Hz UDP / 1 Hz `D1` parity, `retina` + `media-ffi` 720p HEVC RTSP ingest & reconnect, and `SafetyWatchdog` paused-clock tests (Phase 2).
