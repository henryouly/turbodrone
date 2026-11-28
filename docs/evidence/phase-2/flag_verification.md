# Phase 2.2 — Loiley X69 (`x69_lg`) Hardware Flag Verification

> **Status:** `PENDING_PHYSICAL_HARDWARE` (cloud dev environment has no physical Loiley X69 on `172.16.11.1`).

## Protocol Bit Table (from `docs/research/x69_lg.md` & `drone-x69/src/protocol.rs`)

Wrapped UDP packet (`172.16.11.1:23458`, 28 bytes @ 25 Hz):
`ca 47 d5 00 14 00 00 00  66 14 RR PP TT YY F1 F2 00 00 00 00 00 00 00 00 00 00 XX 99`

| Action | Payload Byte | Bitmask (`X69FlagConfig`) | Decompile / Static Status | Live Bench Status |
| :--- | :---: | :---: | :--- | :--- |
| **Emergency Stop** | `byte 6` (`F1`) | `0x02` (`flag_emergency_stop`) | Confirmed in `MainActivityUDP.h()` | Pending live `.pcapng` |
| **Camera Tilt Up** | `byte 7` (`F2`) | `0x08` (`flag_tilt_up`) | Confirmed in `MainActivityUDP.n()` (`btDGUp`) | Pending live `.pcapng` |
| **Camera Tilt Down** | `byte 7` (`F2`) | `0x10` (`flag_tilt_down`) | Confirmed in `MainActivityUDP.m()` (`btDGDown`) | Pending live `.pcapng` |
| **Takeoff** | `byte 6` (`F1`) | `0x01` (`flag_takeoff`) | Candidate from TurboDrone adapter | **Needs live bench confirmation** |
| **Land** | `byte 6` (`F1`) | `0x80` (`flag_land`) | Candidate from TurboDrone adapter | **Needs live bench confirmation** |
| **Calibrate Gyro** | `byte 6` (`F1`) | `0x04` (`flag_calibrate`) | Candidate from TurboDrone adapter | **Needs live bench confirmation** |
| **D1 Keepalive (1 Hz)** | 8-byte datagram | `ca 47 d1 00 00 00 00 00` | Confirmed in `JNICMD.SendD1()` | Verified in loopback test |

## Bench Verification Procedure (Props Removed / Tethered)

1. Connect host Wi-Fi to the Loiley X69 AP (`172.16.11.1`).
2. Start packet capture:
   ```bash
   sudo tcpdump -i wlan0 -w docs/evidence/phase-2/x69_flags_verified.pcapng udp port 23458
   ```
3. Run the hardware-interlocked bench probe for each action and record the physical reaction:
   ```bash
   cd core
   cargo run -p drone-x69 --example flag_probe -- --allow-hardware-x69 tilt-up
   cargo run -p drone-x69 --example flag_probe -- --allow-hardware-x69 tilt-down
   cargo run -p drone-x69 --example flag_probe -- --allow-hardware-x69 takeoff
   cargo run -p drone-x69 --example flag_probe -- --allow-hardware-x69 land
   cargo run -p drone-x69 --example flag_probe -- --allow-hardware-x69 estop
   ```
4. If any firmware bit differs from the defaults above, update [`X69FlagConfig::default()`](../../core/crates/drone-x69/src/protocol.rs) and re-run `cargo test -p drone-x69`.
