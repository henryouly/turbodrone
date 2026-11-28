# Phase 1 E2E Verification Evidence

- **Milestone:** Phase 1 — Foundation, Simulator & Operator Console Skeleton (`1.1`–`1.4`)
- **Run ID:** `20261128T172917Z-75377`
- **Active Mode:** `DRONE_TYPE=sim` (`SIM_VIDEO_MODE=mp4`, `tests/fixtures/sim_test_10s.mp4`) · `ML_BACKEND=none`
- **Outcome:** **PASS**

## Pass Thresholds vs. Measured Results

| Criterion | Threshold | Measured | Status |
| :--- | :--- | :--- | :---: |
| Sustained `<canvas>` FPS (60 s) | `25–30 FPS` | **`29.98 FPS`** (`1,800` frames in `60.03 s`, min `28.0`, max `31.81`) | PASS |
| Local encode / control latency | `< 60 ms` | Encode p50 **`7.02 ms`** / p95 **`14.18 ms`**; Control→HUD p50 **`35.71 ms`** / p95 **`44.00 ms`** | PASS |
| E-Stop zeroing latency | `<= 40 ms` (1 tick) | **`2.00 ms`** (browser `Space` → WS → Rust → WS → DOM `E-STOP` + `0.00` axes) | PASS |
| 60 s console errors / WS disconnects | `0` | **`0`** console errors, **`0`** page errors, **`0`** WS disconnects | PASS |
| Automated test suites & linters | 0 failures / 0 warnings | `20/20` Rust tests, `0` clippy pedantic warnings, `rustfmt` clean, `10/10` Vitest, `tsc --noEmit` clean, `1/1` Playwright E2E | PASS |

## Captured Evidence Artifacts

- [`test_results.txt`](./test_results.txt) — full output of `cargo test --workspace`, `cargo clippy --workspace --all-targets -- -D warnings`, `cargo fmt --all -- --check`, `vitest`, `tsc --noEmit`, and `web/e2e/phase1.spec.ts`.
- [`sim_latency_fps.json`](./sim_latency_fps.json) — 60-second continuous simulator FPS, encode/control latency, E-Stop timing, and `/health` summary exported from the live isolated run.
- [`phase1_console_demo.mp4`](./phase1_console_demo.mp4) — H.264 MP4 recording (`800×500`, `3.44 s`, `ffprobe`-verified) showing live `<canvas>` 720p MP4 video, Takeoff → `AIRBORNE`, keyboard pitch/yaw + camera tilt response in the HUD, and `Space` E-Stop activation.

## Adversarial Review (`/interrogate`) Summary

Three parallel adversaries in isolated worktrees surfaced **16 verified executable findings** across `drone-sim`, `server`, and `web/` — all 16 were fixed and locked down with regression tests prior to this sign-off run:
- **Flight safety & concurrency:** fail-safe neutral axes on last `/ws/control` disconnect, grounded/landed neutral axes consistency, `dt_secs` clamping + finite pose/yaw guards, `SimPhysicsConfig` bound sanitization, `yaw_deg` strict `[0.0, 360.0)` normalization, non-zero `tokio::time::interval` period guard for high `SIM_FPS`.
- **Video pipeline & resource cleanup:** `TcpListener::bind` before spawning background tasks (preventing orphan `ffmpeg` + busy-loop on bind error), `shutdown.changed().is_err()` loop exit, `/ws/video` disconnect `select!` cleanup when video is stopped, non-zero width/height validation on `Mp4VideoSource`/`WebcamVideoSource`, and fast row-slice `SyntheticVideoSource` rendering.
- **SolidJS operator console:** JPEG EOI (`0xFF 0xD9`) validation, `mergeAxes` `NaN`/`±Inf` sanitization, `readGamepadAxes` `undefined` slot tolerance, `Ctrl`/`Meta`/`Alt` chord guard, `ControlPanel` tilt-button active-press tracking, `TelemetryHud` `OFFLINE` priority on disconnect, and inline SVG favicon eliminating `/favicon.ico` 404 errors.

## Stand-In Gaps (Planned for Later Phases)

- Physical **Loiley X69 (`x69_lg`)** UDP RC & `retina` H.265 RTSP hardware integration (`Phase 2`)
- `server/` Python ML UDS gRPC person/face detection & tracking (`Phase 3`) and Known People gallery (`Phase 4`)
- Autonomous Patrol / PID Follow (`Phase 5`), `.mdat`/`.meta` recording (`Phase 6`), Playback (`Phase 7`), Alerts (`Phase 8`), Incidents (`Phase 9`), ArUco (`Phase 10`), and OVMS production hardening (`Phase 11`)
