# Phase 1.1 Verification Evidence

- **Run ID:** `20261128T165004Z-35501`
- **Active Mode:** `DRONE_TYPE=sim` · `ML_BACKEND=none`
- **Toolchain:** `rustc 1.100.0 (0ef1bc386 2026-11-09)`
- **Outcome:** **PASS**

## Commands Run

1. Hardware safety interlock check:
   `DRONE_TYPE=x69_lg .agents/skills/verify-surveillance-drone/scripts/verify-drone launch` → rejected with exit `1` (`refusing DRONE_TYPE=x69_lg without ALLOW_HARDWARE_X69=1`).
2. `.agents/skills/verify-surveillance-drone/scripts/verify-drone launch` → built `core/` workspace and initialized isolated `DATA_DIR` under `/tmp/`.
3. `.agents/skills/verify-surveillance-drone/scripts/verify-drone doctor` → `doctor OK`.
4. `.agents/skills/verify-surveillance-drone/scripts/verify-drone drive all --evidence-dir docs/evidence/phase-1.1` → passed all 12 workspace tests, `clippy --all-targets -- -D warnings`, `rustfmt --check`, and `server` binary smoke execution.
5. `.agents/skills/verify-surveillance-drone/scripts/verify-drone cleanup` → removed temporary run directory and symlink while preserving all files in `docs/evidence/phase-1.1/`.

## Captured Artifacts

- [`core_flight_controls.txt`](./core_flight_controls.txt) — `drone-core` unit test proof (`9 passed; 0 failed`) for `NaN`/`±Inf`/out-of-range clamping, deadzone zeroing, roll/pitch-only speed tier scaling, `{0, 1, 2}` speed & tilt bounds, and E-Stop neutral enforcement.
- [`hardware_abstraction_traits.txt`](./hardware_abstraction_traits.txt) — full workspace test output (`11 passed` in `drone-core` including `Box<dyn FlightTransport>` and `Box<dyn VideoSource>` object safety, `1 passed` in `drone-sim`), zero-warning `clippy`, `rustfmt --check`, and `server` smoke output.

## Stand-In Gaps (Not Yet Implemented in Phase 1.1)

- `drone-sim` kinematic simulation & fixture video source (`Phase 1.2`)
- `core/crates/server` `axum` HTTP `/health` and WebSocket `/ws/video` / `/ws/telemetry` / `/ws/control` hub (`Phase 1.3`)
- `web/` SolidJS console & Playwright browser E2E (`Phase 1.4`)
- Physical Loiley X69 UDP RC & `retina` H.265 RTSP hardware transport (`Phase 2`)
- `server/` Python ML UDS gRPC (`Phase 3`) and `ovms/` OpenVINO Model Server (`Phase 11`)
