# `drone-x69` — Loiley X69 UDP RC Protocol & Transport

Async Rust UDP flight-control protocol and transport crate supporting both hardware revisions of the **Loiley X69** drone.

## Hardware Variants

| Variant (`DRONE_TYPE`) | Companion App / SSID | Gateway IP | RC Port | Wire Format (`X69WireFormat`) | Keepalive | Video Transport |
|---|---|---|---|---|---|---|
| `x69_lg` | `X69 DRONE` (`com.lg.drone`) | `172.16.11.1` | UDP `23458` | `Wrapped28` (`ca 47 d5 00 14 00 00 00` + 20 B payload) | 1 Hz `D1` (`ca 47 d1 00 00 00 00 00`) | RTSP `rtsp://172.16.11.1/live/ch00_1` / UDP H.265 `1234` |
| `x69_lewei` | `X DRONE` / `X69DRONE_xxxxxx` | `192.168.0.1` | UDP `50000` | `Raw20` (unwrapped 20 B `66 14 ... 99`) | None (25 Hz RC stream binds FC) | Lewei TCP `7060` (H.264) / `8060` (`lewei_cmd`) |

### Verified 20-Byte Optical-Flow RC Payload (`66 14 ... 99`)

- `byte 0..1`: `0x66 0x14`
- `byte 2..5`: `roll`, `pitch`, `throttle`, `yaw` (`0..=255`, center `0x80` = `128`)
- `byte 6` (primary flags):
  - `0x01`: takeoff
  - `0x02`: emergency stop (forces axes to neutral `128`, bypasses 40 ms timer)
  - `0x04`: gyro calibrate *(hardware-verified on `x69_lewei`: LED fast-blinks)*
  - `0x08`: flip
  - `0x80`: land
- `byte 7` (secondary flags, momentary):
  - `0x08`: camera tilt up
  - `0x10`: camera tilt down *(hardware-verified on `x69_lewei`: servo moves)*
- `byte 8..17`: `0x00`
- `byte 18`: XOR checksum over `byte 2..18`
- `byte 19`: `0x99`

## Automated Tests

Run all unit tests and loopback UDP 25 Hz cadence integration tests (both `Wrapped28` and `Raw20`):

```bash
cargo test --manifest-path core/Cargo.toml -p drone-x69 -- --nocapture
```

Check examples compile:

```bash
cargo check --manifest-path core/Cargo.toml -p drone-x69 --examples
```

## Hardware Bench Testing (`flag_probe`)

> **Safety checklist before running hardware commands:**
> 1. Remove or guard propellers and place the drone on a flat surface.
> 2. Keep the physical 2.4 GHz remote controller **powered OFF** (otherwise the flight controller ignores Wi-Fi RC packets).
> 3. Disconnect the phone companion app (`X DRONE` / `X69 DRONE`).
> 4. Connect the host to the drone Wi-Fi (`X69DRONE_xxxxxx` for `x69_lewei`, gateway `192.168.0.1`).

### Lewei X69 (`192.168.0.1:50000`, `Raw20`)

```bash
# Gyro calibration (safe, non-spinning — LED blinks rapidly for ~1-2s)
cargo run --manifest-path core/Cargo.toml -p drone-x69 --example flag_probe -- --allow-hardware-x69 --lewei calibrate

# Motorized camera tilt down / up (safe, non-spinning)
cargo run --manifest-path core/Cargo.toml -p drone-x69 --example flag_probe -- --allow-hardware-x69 --lewei tilt-down
cargo run --manifest-path core/Cargo.toml -p drone-x69 --example flag_probe -- --allow-hardware-x69 --lewei tilt-up

# Emergency stop
cargo run --manifest-path core/Cargo.toml -p drone-x69 --example flag_probe -- --allow-hardware-x69 --lewei estop
```

### LG X69 (`172.16.11.1:23458`, `Wrapped28`)

Omit `--lewei` to target the default `172.16.11.1:23458` wrapped protocol:

```bash
cargo run --manifest-path core/Cargo.toml -p drone-x69 --example flag_probe -- --allow-hardware-x69 calibrate
```

## Running the Core Server

```bash
# Lewei X69 (pure-Rust TCP 7060 H.264 video + UDP 50000 Raw20 RC on 192.168.0.1)
DRONE_TYPE=x69_lewei ALLOW_HARDWARE_X69=1 cargo run --manifest-path core/Cargo.toml -p server

# LG X69 (RTSP HEVC video + UDP 23458 Wrapped28 RC on 172.16.11.1)
DRONE_TYPE=x69_lg ALLOW_HARDWARE_X69=1 cargo run --manifest-path core/Cargo.toml -p server
```

Optional overrides:
- `X69_DRONE_IP`: override drone IP (e.g. `127.0.0.1` for loopback testing)
- `X69_CONTROL_PORT`: override UDP RC port
- `X69_LEWEI_VIDEO_PORT`: override Lewei TCP video port (default `7060`)
- `LEWEI_DEOBFUSCATE`: set to `0` to disable `lewei_cmd` frame byte unmunging (default `1`)
- `X69_WIRE_FORMAT`: `raw20` or `wrapped28` (for `x69_lg`)

## Quick Camera Test for Lewei X69 (TCP `7060` / `8060`)

The Lewei X69 variant streams H.264 over proprietary TCP port `7060` (`lewei_cmd`) rather than standard RTSP. To verify live video directly from the command line:

```bash
# Install once (requires internet)
pip install pylwdrone

# Connect to X69DRONE_xxxxxx Wi-Fi and play live low-latency H.264 stream
pylwdrone stream start --out-file - | ffplay -i - -fflags nobuffer -flags low_delay -probesize 32 -sync ext
```
