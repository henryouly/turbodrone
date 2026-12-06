//! Loiley X69 (`x69_lg`) 20-byte optical-flow RC payload and 28-byte native UDP wrapper.
//!
//! Byte-for-byte compatible with `TurboDrone`'s `X69LgRcProtocolAdapter`.

use drone_core::{CameraTiltState, ControlFlags, FlightCommand, SpeedTier};
use serde::{Deserialize, Serialize};

/// Default Loiley X69 (`x69_lg`) drone IP address (`172.16.11.1`).
pub const DEFAULT_DRONE_IP: &str = "172.16.11.1";
/// Default Loiley X69 (`x69_lg`) UDP RC control port (`23458`).
pub const DEFAULT_CONTROL_PORT: u16 = 23458;
/// Default Loiley X69 (`x69_lg`) 720p HEVC RTSP stream URL.
pub const DEFAULT_RTSP_URL: &str = "rtsp://172.16.11.1/live/ch00_1";

/// Default Lewei-variant Loiley X69 (`X69DRONE_xxxxxx`, app `X DRONE`) drone IP (`192.168.0.1`).
pub const DEFAULT_LEWEI_DRONE_IP: &str = "192.168.0.1";
/// Default Lewei-variant Loiley X69 UDP RC control port (`50000`).
pub const DEFAULT_LEWEI_CONTROL_PORT: u16 = 50000;
/// Default Lewei-variant Loiley X69 TCP video stream port (`7060`).
pub const DEFAULT_LEWEI_VIDEO_PORT: u16 = 7060;
/// Default Lewei-variant Loiley X69 TCP camera command port (`8060`).
pub const DEFAULT_LEWEI_CMD_PORT: u16 = 8060;

/// UDP wire framing for Loiley X69 RC control packets.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum X69WireFormat {
    /// Native `libnative_socket.so` 28-byte wrapper (`ca 47 d5 00 <len> <20B payload>`)
    /// plus 1 Hz `D1` keepalive (`172.16.11.1:23458`).
    #[default]
    Wrapped28,
    /// Raw unwrapped 20-byte `66 14 ... 99` optical-flow payload sent directly over UDP
    /// (`192.168.0.1:50000`, Lewei `X69DRONE_xxxxxx` / `X DRONE` hardware revision).
    Raw20,
}

/// 20-byte RC payload framing constants.
pub const START_MARKER: u8 = 0x66;
pub const PAYLOAD_LEN: u8 = 0x14;
pub const END_MARKER: u8 = 0x99;

/// Native `libnative_socket.so` control wrapper header (`ca 47 d5 00`).
pub const CONTROL_WRAPPER_MAGIC: [u8; 4] = [0xCA, 0x47, 0xD5, 0x00];

/// Native `JNICMD.SendD1()` 1 Hz keepalive datagram (`ca 47 d1 00 00 00 00 00`).
pub const D1_KEEPALIVE: [u8; 8] = [0xCA, 0x47, 0xD1, 0x00, 0x00, 0x00, 0x00, 0x00];

/// Configurable bitmask mapping for X69 primary (`byte 6`) and secondary (`byte 7`) flags.
///
/// Defaults match `docs/research/x69_lg.md` and `references/backend/protocols/x69_lg_rc_protocol_adapter.py`.
/// Kept configurable so Phase 2.2 live packet captures can override any firmware-specific bit.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct X69FlagConfig {
    pub flag_takeoff: u8,
    pub flag_emergency_stop: u8,
    pub flag_calibrate: u8,
    pub flag_flip: u8,
    pub flag_land: u8,
    pub flag_tilt_up: u8,
    pub flag_tilt_down: u8,
}

impl Default for X69FlagConfig {
    fn default() -> Self {
        Self {
            flag_takeoff: 0x01,
            flag_emergency_stop: 0x02,
            flag_calibrate: 0x04,
            flag_flip: 0x08,
            flag_land: 0x80,
            flag_tilt_up: 0x08,
            flag_tilt_down: 0x10,
        }
    }
}

/// Raw `0..=255` stick values (centered at `128`) for direct protocol parity tests.
#[derive(Debug, Clone, Copy)]
pub struct RawX69Axes {
    pub roll: f32,
    pub pitch: f32,
    pub throttle: f32,
    pub yaw: f32,
}

/// Maps a normalized axis (`-1.0..=1.0`) to an X69 byte centered at `128` (`0..=255`).
///
/// Matches `TurboDrone`'s `StickRange(0, 128, 255)`:
/// - `>= 0.0`: `128 + value * 127` (truncated via `int(...)` in Python)
/// - `< 0.0`: `128 + value * 128`
#[allow(clippy::cast_possible_truncation, clippy::cast_sign_loss)]
pub fn normalized_axis_to_byte(value: f32) -> u8 {
    if !value.is_finite() {
        return 128;
    }
    let clamped = value.clamp(-1.0, 1.0);
    let raw = if clamped >= 0.0 {
        128.0 + clamped * 127.0
    } else {
        128.0 + clamped * 128.0
    };
    raw.clamp(0.0, 255.0) as u8
}

/// Scales a raw `0..=255` roll/pitch value around `128` using the active [`SpeedTier`].
///
/// Matches `X69LgRcProtocolAdapter._scale_axis`: `128 + (raw - 128) * scale`.
#[allow(clippy::cast_possible_truncation, clippy::cast_sign_loss)]
pub fn scale_raw_axis(raw: f32, tier: SpeedTier) -> u8 {
    let scale = tier.scale();
    let scaled = if scale >= 1.0 {
        raw
    } else {
        128.0 + (raw - 128.0) * scale
    };
    scaled.clamp(0.0, 255.0) as u8
}

/// Computes the X69 XOR checksum over payload bytes `2..18`.
pub fn xor_checksum(slice: &[u8]) -> u8 {
    slice.iter().fold(0_u8, |acc, &b| acc ^ b)
}

/// Builds the 20-byte `66 14 ... 99` RC payload from a [`FlightCommand`].
///
/// Roll and pitch are scaled by `command.speed_tier`; throttle and yaw are unscaled.
/// If `command.flags.emergency_stop` is set, axes are forced neutral (`128`).
pub fn build_control_payload(command: &FlightCommand, flags_cfg: X69FlagConfig) -> [u8; 20] {
    let effective = command.effective_axes();
    let mut packet = [0_u8; 20];
    packet[0] = START_MARKER;
    packet[1] = PAYLOAD_LEN;
    packet[2] = normalized_axis_to_byte(effective.roll());
    packet[3] = normalized_axis_to_byte(effective.pitch());
    packet[4] = normalized_axis_to_byte(effective.throttle());
    packet[5] = normalized_axis_to_byte(effective.yaw());
    packet[6] = build_primary_flags(command.flags, false, flags_cfg);
    packet[7] = build_secondary_flags(command.camera_tilt, flags_cfg);
    packet[18] = xor_checksum(&packet[2..18]);
    packet[19] = END_MARKER;
    packet
}

/// Builds a 20-byte RC payload directly from raw `0..=255` stick values (for exact parity tests).
pub fn build_control_payload_raw(
    axes: RawX69Axes,
    speed_tier: SpeedTier,
    camera_tilt: CameraTiltState,
    flags: ControlFlags,
    flip: bool,
    flags_cfg: X69FlagConfig,
) -> [u8; 20] {
    #[allow(clippy::cast_possible_truncation, clippy::cast_sign_loss)]
    let raw_byte = |v: f32| v.clamp(0.0, 255.0) as u8;

    let mut packet = [0_u8; 20];
    packet[0] = START_MARKER;
    packet[1] = PAYLOAD_LEN;
    packet[2] = scale_raw_axis(axes.roll, speed_tier);
    packet[3] = scale_raw_axis(axes.pitch, speed_tier);
    packet[4] = raw_byte(axes.throttle);
    packet[5] = raw_byte(axes.yaw);
    packet[6] = build_primary_flags(flags, flip, flags_cfg);
    packet[7] = build_secondary_flags(camera_tilt, flags_cfg);
    packet[18] = xor_checksum(&packet[2..18]);
    packet[19] = END_MARKER;
    packet
}

/// Wraps a 20-byte RC payload into the 28-byte `ca 47 d5 00 14 00 00 00 <payload>` UDP datagram.
pub fn wrap_control_payload(payload: &[u8; 20]) -> [u8; 28] {
    let mut wire = [0_u8; 28];
    wire[0..4].copy_from_slice(&CONTROL_WRAPPER_MAGIC);
    wire[4..8].copy_from_slice(&20_u32.to_le_bytes());
    wire[8..28].copy_from_slice(payload);
    wire
}

/// Builds the complete 28-byte wrapped UDP control packet for a [`FlightCommand`].
pub fn build_control_packet(command: &FlightCommand, flags_cfg: X69FlagConfig) -> [u8; 28] {
    let payload = build_control_payload(command, flags_cfg);
    wrap_control_payload(&payload)
}

/// Encodes a [`FlightCommand`] into a stack buffer for the requested [`X69WireFormat`],
/// returning the populated byte slice (`28` bytes for `Wrapped28`, `20` bytes for `Raw20`).
pub fn encode_wire_packet<'a>(
    command: &FlightCommand,
    flags_cfg: X69FlagConfig,
    wire_format: X69WireFormat,
    buf: &'a mut [u8; 28],
) -> &'a [u8] {
    match wire_format {
        X69WireFormat::Wrapped28 => {
            *buf = build_control_packet(command, flags_cfg);
            &buf[..28]
        }
        X69WireFormat::Raw20 => {
            let payload = build_control_payload(command, flags_cfg);
            buf[..20].copy_from_slice(&payload);
            &buf[..20]
        }
    }
}

fn build_primary_flags(flags: ControlFlags, flip: bool, cfg: X69FlagConfig) -> u8 {
    let mut out = 0_u8;
    if flags.takeoff {
        out |= cfg.flag_takeoff;
    }
    if flags.emergency_stop {
        out |= cfg.flag_emergency_stop;
    }
    if flags.calibrate {
        out |= cfg.flag_calibrate;
    }
    if flip {
        out |= cfg.flag_flip;
    }
    if flags.land {
        out |= cfg.flag_land;
    }
    out
}

const fn build_secondary_flags(tilt: CameraTiltState, cfg: X69FlagConfig) -> u8 {
    match tilt {
        CameraTiltState::Neutral => 0x00,
        CameraTiltState::Down => cfg.flag_tilt_down,
        CameraTiltState::Up => cfg.flag_tilt_up,
    }
}

#[cfg(test)]
mod tests {
    //! Byte-for-byte parity tests ported from `references/backend/tests/test_x69_lg_protocol.py`.

    use super::*;
    use drone_core::StickAxes;

    #[test]
    fn idle_packet_matches_lg_optical_flow_shape() {
        let cmd = FlightCommand {
            speed_tier: SpeedTier::High,
            ..FlightCommand::neutral()
        };
        let packet = build_control_payload(&cmd, X69FlagConfig::default());

        assert_eq!(packet.len(), 20);
        assert_eq!(packet[0], 0x66);
        assert_eq!(packet[1], 0x14);
        assert_eq!(&packet[2..6], &[128, 128, 128, 128]);
        assert_eq!(packet[6], 0);
        assert_eq!(packet[7], 0);
        assert_eq!(&packet[8..18], &[0_u8; 10]);
        assert_eq!(packet[18], 0);
        assert_eq!(packet[19], 0x99);
    }

    #[test]
    fn one_shot_flags_and_checksum_match_python_adapter() {
        let flags = ControlFlags {
            takeoff: true,
            land: true,
            emergency_stop: true,
            calibrate: true,
        };
        let packet = build_control_payload_raw(
            RawX69Axes {
                roll: 128.0,
                pitch: 128.0,
                throttle: 128.0,
                yaw: 128.0,
            },
            SpeedTier::High,
            CameraTiltState::Neutral,
            flags,
            true,
            X69FlagConfig::default(),
        );

        assert_eq!(packet[6], 0x8F);
        assert_eq!(packet[18], xor_checksum(&packet[2..18]));
    }

    #[test]
    fn camera_tilt_up_down_bits_are_momentary_state() {
        let cfg = X69FlagConfig::default();

        let up = build_control_payload(
            &FlightCommand {
                camera_tilt: CameraTiltState::Up,
                ..FlightCommand::neutral()
            },
            cfg,
        );
        assert_eq!(up[7], 0x08);

        let down = build_control_payload(
            &FlightCommand {
                camera_tilt: CameraTiltState::Down,
                ..FlightCommand::neutral()
            },
            cfg,
        );
        assert_eq!(down[7], 0x10);

        let neutral = build_control_payload(&FlightCommand::neutral(), cfg);
        assert_eq!(neutral[7], 0x00);
    }

    #[test]
    fn speed_scale_affects_roll_and_pitch_only() {
        let packet = build_control_payload_raw(
            RawX69Axes {
                roll: 228.0,
                pitch: 28.0,
                throttle: 228.0,
                yaw: 28.0,
            },
            SpeedTier::Medium,
            CameraTiltState::Neutral,
            ControlFlags::default(),
            false,
            X69FlagConfig::default(),
        );

        assert_eq!(packet[2], 203);
        assert_eq!(packet[3], 53);
        assert_eq!(packet[4], 228);
        assert_eq!(packet[5], 28);
    }

    #[test]
    fn wire_packet_wraps_control_payload_like_native_socket() {
        let wire = build_control_packet(&FlightCommand::neutral(), X69FlagConfig::default());

        assert_eq!(&wire[0..4], &[0xCA, 0x47, 0xD5, 0x00]);
        assert_eq!(u32::from_le_bytes(wire[4..8].try_into().unwrap()), 20);
        assert_eq!(wire.len(), 28);
        assert_eq!(&wire[8..10], &[0x66, 0x14]);
        assert_eq!(wire[27], 0x99);
    }

    #[test]
    fn d1_keepalive_matches_native_socket() {
        assert_eq!(
            D1_KEEPALIVE,
            [0xCA, 0x47, 0xD1, 0x00, 0x00, 0x00, 0x00, 0x00]
        );
    }

    #[test]
    fn estop_forces_neutral_axes_in_wire_packet() {
        let cmd = FlightCommand {
            axes: StickAxes::new(1.0, 1.0, 1.0, 1.0),
            speed_tier: SpeedTier::High,
            camera_tilt: CameraTiltState::Neutral,
            flags: ControlFlags {
                emergency_stop: true,
                ..ControlFlags::default()
            },
        };
        let wire = build_control_packet(&cmd, X69FlagConfig::default());
        assert_eq!(&wire[10..14], &[128, 128, 128, 128]);
        assert_eq!(wire[14], 0x02);
    }

    #[test]
    fn raw20_wire_format_emits_unwrapped_20_byte_lewei_packet() {
        let cmd = FlightCommand {
            camera_tilt: CameraTiltState::Down,
            flags: ControlFlags {
                calibrate: true,
                ..ControlFlags::default()
            },
            ..FlightCommand::neutral()
        };
        let mut buf = [0_u8; 28];
        let wire = encode_wire_packet(&cmd, X69FlagConfig::default(), X69WireFormat::Raw20, &mut buf);

        assert_eq!(wire.len(), 20);
        assert_eq!(wire[0], 0x66);
        assert_eq!(wire[1], 0x14);
        assert_eq!(&wire[2..6], &[128, 128, 128, 128]);
        assert_eq!(wire[6], 0x04); // hardware-verified gyro calibrate
        assert_eq!(wire[7], 0x10); // hardware-verified camera tilt down
        assert_eq!(wire[18], 0x04 ^ 0x10);
        assert_eq!(wire[19], 0x99);
    }
}
