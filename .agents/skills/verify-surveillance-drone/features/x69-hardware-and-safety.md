# Loiley X69 hardware transport, HEVC RTSP ingest, and safety watchdogs

Phase 2 adds the Loiley X69 (`x69_lg`) 25 Hz UDP RC transport (`drone-x69`), pure-Rust `retina` H.265 RTSP/TCP ingest with thin `libavcodec`/`libswscale` C FFI decoding (`media` + `media-ffi`), and deterministic Rust safety watchdogs (`SafetyWatchdog` in `drone-core`, wired into `server` and `web/`).

## Sub-features

- `x69-udp-protocol` builds 28-byte wrapped RC packets (`ca 47 d5 00 14 00 00 00` + `66 14 ... 99` XOR checksum) at 25 Hz and 8-byte `D1` keepalives at 1 Hz with roll/pitch-only speed scaling and momentary tilt bits (`0x08`/`0x10`).
- `rtsp-hevc-ingest` pulls H.265 over RTSP/TCP via `retina`, waits for an IDR keyframe, decodes 720p frames via `media-ffi` (`vaapi` with CPU fallback), and auto-reconnects within `< 5 s` on server restart.
- `safety-watchdogs` enforces E-Stop lockout until explicit reset, video-stall hover (`2.0 s`) and auto-land (`8.0 s`), flight-time warning (`80%`) and auto-land (`100%`), and WS-disconnect hover/auto-land (`10.0 s`).
- `hardware-safety-interlock` refuses non-loopback `DRONE_TYPE=x69_lg` launch unless `ALLOW_HARDWARE_X69=1` is explicitly set.

## How to get to it (user POV)

- Run `core/` with `DRONE_TYPE=x69_lg ALLOW_HARDWARE_X69=1` when connected to the Loiley X69 Wi-Fi AP (`172.16.11.1`), or run offline automated verification against loopback UDP and the local mock RTSP/TCP H.265 server.
- Active safety warnings (`video_stall_hover`, `flight_timer_warning`, `estop_locked`, `ws_disconnect_hover`) appear in the `web/` Telemetry HUD (`data-testid="hud-warnings"`).

## Driving it with verify-drone

Preconditions:

- `[SIM]` Local Rust toolchain + `libavcodec-dev`/`libswscale-dev`/`libavutil-dev` + `ffmpeg` installed.
- `[HARDWARE-X69]` Physical Loiley X69 on `172.16.11.1` with prop guards on and `ALLOW_HARDWARE_X69=1` (required only for live bench/flight steps).

- **Run X69 protocol & 5-second loopback UDP cadence test.** Execute `cd core && cargo test -p drone-x69`. All 7 parity tests and the 5s `25 Hz ± 1 Hz` RC / `1 Hz ± 0.1 Hz` D1 cadence test pass.
- **Run RTSP/TCP H.265 ingest & reconnect test.** Execute `cd core && cargo test -p media-ffi -p media`. Decodes `1280×720` HEVC to RGB24 + valid JPEG and recovers automatically in `< 5 s` after mid-stream mock RTSP server kill/restart.
- **Run paused-clock safety watchdog tests.** Execute `cd core && cargo test -p drone-core safety`. All 4 deterministic watchdog tests pass in `< 0.05 s`.
- **Verify hardware safety interlock.** Execute `cd core && DRONE_TYPE=x69_lg ./target/debug/server`. Exits with status `2` and refuses to transmit to `172.16.11.1`.

## Gotchas

- `retina 0.4.22` requires `pretty-hex = 0.4.1` in `core/Cargo.lock` (`pretty-hex 0.4.3` introduced a breaking `HexConfig::autoskip` field).
- On hosts without `/dev/dri/renderD128` (cloud VMs), `media-ffi` logs one `No VA display found` line and cleanly falls back to software CPU HEVC decoding.
- Physical Loiley X69 flag capture (`docs/evidence/phase-2/x69_flags_verified.pcapng`) and indoor flight (`x69_manual_flight.mp4`) are `[HARDWARE-X69]` and must be classified `verified-unreachable` on offline hosts.
