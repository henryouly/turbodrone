# Phase 2 Verification Evidence

- **Milestone:** Phase 2 — Loiley X69 (`x69_lg`) Hardware Integration & Safety Rails (`2.1`–`2.4`)
- **Offline Software & Protocol Gate:** **PASS**
- **Physical Loiley X69 HIL Gate (`[HARDWARE-X69]`):** **`verified-unreachable`** (no physical Loiley X69 on `172.16.11.1` in this cloud environment)

## Offline Verification Results (Proven)

| Sub-Phase | Verification Executed | Result |
| :--- | :--- | :---: |
| **2.1 — X69 UDP RC Transport (`drone-x69`)** | 7 byte-parity unit tests ported from `test_x69_lg_protocol.py` + 5-second loopback UDP cadence test (`25 Hz ± 1 Hz` 28-byte RC packets, `1 Hz ± 0.1 Hz` `D1` keepalive, one-shot takeoff auto-clear, momentary tilt bits) | **PASS** |
| **2.3 — 720p HEVC RTSP/TCP (`media` + `media-ffi`)** | Pure-Rust `retina` RTSP/TCP H.265 client + SentryShot-style thin `libavcodec`/`libswscale` C FFI (`media-ffi`, VA-API probe with CPU fallback) + `turbojpeg` JPEG output + mid-stream mock RTSP server kill/restart recovery in `1.09 s` (`< 5 s`) | **PASS** |
| **2.4 — Core Safety Watchdogs (`drone-core` + `server`)** | Deterministic `tokio::time::pause()` tests proving E-Stop lockout until reset, video stall hover at `2.0 s` / land at `8.0 s`, flight timer warning at `80%` (`240 s`) / land at `100%` (`300 s`), and WS-disconnect immediate hover / land at `10.0 s`; wired into `server` + `web/` Telemetry HUD | **PASS** |
| **Hardware Interlock** | `DRONE_TYPE=x69_lg ./target/debug/server` without `ALLOW_HARDWARE_X69=1` rejected with exit `2` | **PASS** |

## Captured Artifacts

- [`watchdog_test_results.txt`](./watchdog_test_results.txt) — full output of `cargo test -p drone-core -p drone-x69 -p media-ffi -p media`, `cargo test -p server --test ws_hub`, `cargo clippy --workspace --all-targets -- -D warnings`, `cargo fmt --all -- --check`, and hardware safety interlock check.
- [`flag_verification.md`](./flag_verification.md) — Phase 2.2 protocol bit table and bench-test `tcpdump` / `flag_probe` checklist.

## Unreachable Physical Hardware Gaps (`[HARDWARE-X69]`)

- `x69_flags_verified.pcapng` — live Wireshark/tcpdump capture confirming `FLAG_TAKEOFF`/`FLAG_LAND`/`FLAG_EMERGENCY_STOP`/`tilt` on physical Loiley X69 (`172.16.11.1:23458`).
- `x69_manual_flight.mp4` — live indoor manual flight video (prop guards on) + 3-minute physical X69 RTSP stream stability bench test.
