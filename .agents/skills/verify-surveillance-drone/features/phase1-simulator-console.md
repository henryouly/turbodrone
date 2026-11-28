# Phase 1 simulator and operator console

The Phase 1 simulator and operator console lets an operator stream 720p MP4 video from `drone-sim` over `/ws/video` onto a SolidJS `<canvas>`, fly the virtual drone with keyboard (`WASD`, Arrows, `PageUp`/`PageDown`) or gamepad controls over `/ws/control`, observe live telemetry on `/ws/telemetry`, and trigger an immediate `Space` E-Stop.

## Sub-features

- `sim-video-stream` decodes the 10-second 720p MP4 fixture via `Mp4VideoSource`, encodes JPEG via `turbojpeg`, and broadcasts `[u64 BE frame_id][JPEG]` over `/ws/video` with a size-2 dropping queue per client.
- `sim-canvas-player` decodes binary `/ws/video` frames via `createImageBitmap` and paints non-blank frames at `25–30 FPS` with monotonically increasing `frame_id`.
- `sim-keyboard-controls` drives takeoff, pitch/roll/yaw/throttle, speed tiers (`1`/`2`/`3`), and camera tilt (`PageUp`/`PageDown`), ignoring `Ctrl`/`Meta`/`Alt` browser chords and zeroing axes automatically if `/ws/control` disconnects.
- `sim-estop-immediacy` triggers E-Stop via `Space` or the `E-STOP (Space)` button, zeroing virtual axes within `<= 40 ms` and locking out flight until `Reset E-Stop`.

## How to get to it (user POV)

- Open the SolidJS operator console at `BASE_URL` (served directly by `core/` when `STATIC_DIR=web/dist` or via Vite dev server).
- Click `Takeoff` (or press `T`), fly using `W/A/S/D` + `Arrow*` + `PageUp`/`PageDown`, and press `Space` (or click `E-STOP (Space)`) to trigger emergency stop.

## Driving it with verify-drone

Preconditions:

- `[SIM]` Stack launched and healthy (`.agents/skills/verify-surveillance-drone/scripts/verify-drone launch` followed by `verify-drone doctor` returning `doctor OK`).

- **Run full Phase 1 E2E & 60s benchmark.** Execute `.agents/skills/verify-surveillance-drone/scripts/verify-drone drive phase1-e2e --evidence-dir docs/evidence/phase-1`.
- **Verify test suite proof.** Confirm `docs/evidence/phase-1/test_results.txt` shows `cargo test --workspace` passing (`20` tests), zero-warning `clippy`, `vitest` (`10` tests), `tsc --noEmit`, and `web/e2e/phase1.spec.ts` passing with zero console errors.
- **Verify 60-second FPS & latency proof.** Confirm `docs/evidence/phase-1/sim_latency_fps.json` reports `passed: true`, `avg_canvas_fps >= 25`, `server_encode_ms_p95 < 60`, `estop_latency_ms <= 40`, `console_error_count == 0`, and `ws_disconnect_count == 0`.
- **Verify demo video proof.** Confirm `docs/evidence/phase-1/phase1_console_demo.mp4` exists, is non-empty, and validates with `ffprobe`.

## Gotchas

- Automated runs execute against `DRONE_TYPE=sim` (`[SIM]`) using `tests/fixtures/sim_test_10s.mp4`; physical Loiley X69 hardware (`[HARDWARE-X69]`) is not implemented until Phase 2.
- Always run `verify-drone cleanup` after both passing and failing runs so the background `core/` server and `ffmpeg` child process are terminated cleanly.
- Do not press `Ctrl+T` / `Meta+W` expecting flight input — modified key chords are intentionally ignored so browser shortcuts never move the drone.
