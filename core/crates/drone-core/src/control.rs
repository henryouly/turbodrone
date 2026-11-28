//! Normalized stick inputs, speed tiers, camera tilt state, and flight commands.

use serde::{Deserialize, Serialize};
use thiserror::Error;

/// Error returned when converting an out-of-range integer into a bounded control enum.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Error)]
#[error("invalid {kind} value {value}; expected 0..={max}")]
pub struct InvalidControlValue {
    /// Name of the control enum being parsed.
    pub kind: &'static str,
    /// The rejected raw value.
    pub value: u8,
    /// Maximum valid value (inclusive).
    pub max: u8,
}

/// Sanitizes a single normalized stick axis to `[-1.0, 1.0]`.
///
/// Non-finite inputs (`NaN`, `+inf`, `-inf`) fail safe to `0.0` (neutral).
/// Negative zero (`-0.0`) is normalized to `0.0`.
pub fn sanitize_axis(value: f32) -> f32 {
    if !value.is_finite() {
        return 0.0;
    }
    let clamped = value.clamp(-1.0, 1.0);
    if clamped == 0.0 { 0.0 } else { clamped }
}

/// Applies a symmetric deadzone around `0.0` after sanitizing `value`.
///
/// Any axis whose absolute value is `<= deadzone` (for `deadzone > 0.0`) is
/// zeroed. Non-finite or non-positive deadzones leave the sanitized axis
/// unchanged; deadzones `>= 1.0` zero the axis.
pub fn apply_deadzone(value: f32, deadzone: f32) -> f32 {
    let v = sanitize_axis(value);
    if !deadzone.is_finite() || deadzone <= 0.0 {
        return v;
    }
    if deadzone >= 1.0 || v.abs() <= deadzone {
        0.0
    } else {
        v
    }
}

/// Clamps a sanitized axis to `[-max_magnitude, +max_magnitude]`.
///
/// Non-finite or non-positive bounds fail safe to `0.0`. Bounds above `1.0`
/// are capped at `1.0`.
pub fn clamp_axis(value: f32, max_magnitude: f32) -> f32 {
    let v = sanitize_axis(value);
    if !max_magnitude.is_finite() || max_magnitude <= 0.0 {
        return 0.0;
    }
    let limit = max_magnitude.min(1.0);
    let clamped = v.clamp(-limit, limit);
    if clamped == 0.0 { 0.0 } else { clamped }
}

#[derive(Debug, Clone, Copy, Deserialize)]
struct RawStickAxes {
    #[serde(default)]
    roll: f32,
    #[serde(default)]
    pitch: f32,
    #[serde(default)]
    throttle: f32,
    #[serde(default)]
    yaw: f32,
}

/// Normalized 4-axis flight stick state, guaranteed finite and within `[-1.0, 1.0]`.
///
/// Convention:
/// - `roll`: `-1.0` left, `+1.0` right
/// - `pitch`: `-1.0` backward, `+1.0` forward
/// - `throttle`: `-1.0` descend, `+1.0` ascend
/// - `yaw`: `-1.0` rotate counter-clockwise (left), `+1.0` rotate clockwise (right)
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
#[serde(from = "RawStickAxes")]
pub struct StickAxes {
    roll: f32,
    pitch: f32,
    throttle: f32,
    yaw: f32,
}

impl StickAxes {
    /// All four axes centered at `0.0`.
    pub const NEUTRAL: Self = Self {
        roll: 0.0,
        pitch: 0.0,
        throttle: 0.0,
        yaw: 0.0,
    };

    /// Constructs a sanitized `StickAxes`, clamping finite values to `[-1.0, 1.0]`
    /// and zeroing any non-finite inputs (`NaN`, `±inf`).
    pub fn new(roll: f32, pitch: f32, throttle: f32, yaw: f32) -> Self {
        Self {
            roll: sanitize_axis(roll),
            pitch: sanitize_axis(pitch),
            throttle: sanitize_axis(throttle),
            yaw: sanitize_axis(yaw),
        }
    }

    /// Lateral roll axis in `[-1.0, 1.0]`.
    pub const fn roll(self) -> f32 {
        self.roll
    }

    /// Longitudinal pitch axis in `[-1.0, 1.0]`.
    pub const fn pitch(self) -> f32 {
        self.pitch
    }

    /// Vertical throttle axis in `[-1.0, 1.0]`.
    pub const fn throttle(self) -> f32 {
        self.throttle
    }

    /// Rotational yaw axis in `[-1.0, 1.0]`.
    pub const fn yaw(self) -> f32 {
        self.yaw
    }

    /// Returns `true` when all four axes are strictly `0.0`.
    pub fn is_neutral(self) -> bool {
        self.roll == 0.0 && self.pitch == 0.0 && self.throttle == 0.0 && self.yaw == 0.0
    }

    /// Applies a uniform symmetric deadzone to all four axes.
    #[must_use]
    pub fn with_deadzone(self, deadzone: f32) -> Self {
        Self {
            roll: apply_deadzone(self.roll, deadzone),
            pitch: apply_deadzone(self.pitch, deadzone),
            throttle: apply_deadzone(self.throttle, deadzone),
            yaw: apply_deadzone(self.yaw, deadzone),
        }
    }

    /// Clamps all four axes to `[-max_magnitude, +max_magnitude]`.
    #[must_use]
    pub fn clamped(self, max_magnitude: f32) -> Self {
        Self {
            roll: clamp_axis(self.roll, max_magnitude),
            pitch: clamp_axis(self.pitch, max_magnitude),
            throttle: clamp_axis(self.throttle, max_magnitude),
            yaw: clamp_axis(self.yaw, max_magnitude),
        }
    }

    /// Applies speed-tier scaling to `roll` and `pitch` only, leaving `throttle`
    /// and `yaw` unscaled (matching the Loiley X69 `x69_lg` control model).
    #[must_use]
    pub fn scaled_for_speed(self, tier: SpeedTier) -> Self {
        let scale = tier.scale();
        Self {
            roll: sanitize_axis(self.roll * scale),
            pitch: sanitize_axis(self.pitch * scale),
            throttle: self.throttle,
            yaw: self.yaw,
        }
    }
}

impl Default for StickAxes {
    fn default() -> Self {
        Self::NEUTRAL
    }
}

impl From<RawStickAxes> for StickAxes {
    fn from(raw: RawStickAxes) -> Self {
        Self::new(raw.roll, raw.pitch, raw.throttle, raw.yaw)
    }
}

/// Discrete roll/pitch speed tier (`0..=2`), matching the Loiley X69 speed steps.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(try_from = "u8", into = "u8")]
#[repr(u8)]
pub enum SpeedTier {
    /// Low speed (`0.55` roll/pitch scale).
    Low = 0,
    /// Medium speed (`0.75` roll/pitch scale, default).
    #[default]
    Medium = 1,
    /// Full speed (`1.0` roll/pitch scale).
    High = 2,
}

impl SpeedTier {
    /// Returns the roll/pitch scaling factor for this tier.
    pub const fn scale(self) -> f32 {
        match self {
            Self::Low => 0.55,
            Self::Medium => 0.75,
            Self::High => 1.0,
        }
    }

    /// Returns the numeric index (`0`, `1`, or `2`).
    pub const fn as_u8(self) -> u8 {
        self as u8
    }

    /// Converts an arbitrary integer index into a valid `SpeedTier` by clamping
    /// values `< 0` to `Low` (`0`) and values `> 2` to `High` (`2`).
    pub const fn from_index_clamped(index: i32) -> Self {
        if index <= 0 {
            Self::Low
        } else if index == 1 {
            Self::Medium
        } else {
            Self::High
        }
    }
}

impl From<SpeedTier> for u8 {
    fn from(tier: SpeedTier) -> Self {
        tier.as_u8()
    }
}

impl TryFrom<u8> for SpeedTier {
    type Error = InvalidControlValue;

    fn try_from(value: u8) -> Result<Self, Self::Error> {
        match value {
            0 => Ok(Self::Low),
            1 => Ok(Self::Medium),
            2 => Ok(Self::High),
            _ => Err(InvalidControlValue {
                kind: "speed_tier",
                value,
                max: 2,
            }),
        }
    }
}

/// Momentary camera gimbal tilt command (`0 = neutral`, `1 = down`, `2 = up`).
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(try_from = "u8", into = "u8")]
#[repr(u8)]
pub enum CameraTiltState {
    /// Hold current camera angle (`0`).
    #[default]
    Neutral = 0,
    /// Pulse camera servo downward (`1`, maps to `x69_lg` byte 7 `0x10`).
    Down = 1,
    /// Pulse camera servo upward (`2`, maps to `x69_lg` byte 7 `0x08`).
    Up = 2,
}

impl CameraTiltState {
    /// Returns the numeric state (`0`, `1`, or `2`).
    pub const fn as_u8(self) -> u8 {
        self as u8
    }

    /// Converts an arbitrary integer into a valid `CameraTiltState` in `{0, 1, 2}`
    /// by clamping `< 0` to `Neutral (0)` and `> 2` to `Up (2)`.
    pub const fn from_raw_clamped(raw: i32) -> Self {
        if raw <= 0 {
            Self::Neutral
        } else if raw == 1 {
            Self::Down
        } else {
            Self::Up
        }
    }
}

impl From<CameraTiltState> for u8 {
    fn from(state: CameraTiltState) -> Self {
        state.as_u8()
    }
}

impl TryFrom<u8> for CameraTiltState {
    type Error = InvalidControlValue;

    fn try_from(value: u8) -> Result<Self, Self::Error> {
        match value {
            0 => Ok(Self::Neutral),
            1 => Ok(Self::Down),
            2 => Ok(Self::Up),
            _ => Err(InvalidControlValue {
                kind: "camera_tilt_state",
                value,
                max: 2,
            }),
        }
    }
}

/// One-shot flight control flags sent alongside stick axes.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize)]
#[allow(clippy::struct_excessive_bools)]
pub struct ControlFlags {
    /// Request takeoff (`x69_lg` byte 6 `0x01`).
    #[serde(default)]
    pub takeoff: bool,
    /// Request landing (`x69_lg` byte 6 `0x80`).
    #[serde(default)]
    pub land: bool,
    /// Immediate motor cut / emergency stop (`x69_lg` byte 6 `0x02`).
    #[serde(default)]
    pub emergency_stop: bool,
    /// Request gyro calibration (`x69_lg` byte 6 `0x04`).
    #[serde(default)]
    pub calibrate: bool,
}

/// Complete flight control command transmitted to a [`crate::FlightTransport`].
#[derive(Debug, Clone, Copy, Default, PartialEq, Serialize, Deserialize)]
pub struct FlightCommand {
    /// Normalized stick axes (`-1.0..=1.0`).
    pub axes: StickAxes,
    /// Active speed tier (`0..=2`), applied to roll and pitch only.
    pub speed_tier: SpeedTier,
    /// Momentary camera tilt state (`0 = neutral`, `1 = down`, `2 = up`).
    pub camera_tilt: CameraTiltState,
    /// One-shot flight flags.
    #[serde(default)]
    pub flags: ControlFlags,
}

impl FlightCommand {
    /// Neutral hover/idle command with default speed tier and no flags set.
    pub fn neutral() -> Self {
        Self::default()
    }

    /// Emergency-stop command with neutral axes and `emergency_stop = true`.
    pub fn emergency_stop() -> Self {
        Self {
            axes: StickAxes::NEUTRAL,
            flags: ControlFlags {
                emergency_stop: true,
                ..ControlFlags::default()
            },
            ..Self::default()
        }
    }

    /// Returns the effective axes to transmit: neutral if `emergency_stop` is set,
    /// otherwise `axes` scaled by `speed_tier` (roll and pitch only).
    pub fn effective_axes(&self) -> StickAxes {
        if self.flags.emergency_stop {
            StickAxes::NEUTRAL
        } else {
            self.axes.scaled_for_speed(self.speed_tier)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn approx_eq(a: f32, b: f32) -> bool {
        (a - b).abs() < 1e-6
    }

    #[test]
    fn sanitize_axis_clamps_out_of_range_and_zeroes_non_finite() {
        assert_eq!(sanitize_axis(f32::NAN), 0.0);
        assert_eq!(sanitize_axis(f32::INFINITY), 0.0);
        assert_eq!(sanitize_axis(f32::NEG_INFINITY), 0.0);
        assert_eq!(sanitize_axis(2.5), 1.0);
        assert_eq!(sanitize_axis(-99.0), -1.0);
        assert_eq!(sanitize_axis(0.42), 0.42);

        let neg_zero = sanitize_axis(-0.0);
        assert_eq!(neg_zero, 0.0);
        assert!(neg_zero.is_sign_positive());
    }

    #[test]
    fn stick_axes_new_enforces_bounds_and_nan_safety() {
        let axes = StickAxes::new(f32::NAN, 1.8, -3.2, f32::INFINITY);
        assert_eq!(axes.roll(), 0.0);
        assert_eq!(axes.pitch(), 1.0);
        assert_eq!(axes.throttle(), -1.0);
        assert_eq!(axes.yaw(), 0.0);
    }

    #[test]
    fn stick_axes_deserialize_clamps_malformed_inputs() {
        let json = r#"{"roll": 5.0, "pitch": -2.5, "throttle": 0.25, "yaw": -0.75}"#;
        let axes: StickAxes = serde_json::from_str(json).expect("valid JSON");
        assert_eq!(axes.roll(), 1.0);
        assert_eq!(axes.pitch(), -1.0);
        assert_eq!(axes.throttle(), 0.25);
        assert_eq!(axes.yaw(), -0.75);
    }

    #[test]
    fn deadzone_zeroes_small_inputs_and_preserves_larger_ones() {
        let axes = StickAxes::new(0.04, -0.05, 0.051, -0.8);
        let filtered = axes.with_deadzone(0.05);
        assert_eq!(filtered.roll(), 0.0);
        assert_eq!(filtered.pitch(), 0.0);
        assert!(approx_eq(filtered.throttle(), 0.051));
        assert!(approx_eq(filtered.yaw(), -0.8));

        // Edge cases for deadzone parameter itself.
        assert_eq!(apply_deadzone(0.3, 0.0), 0.3);
        assert_eq!(apply_deadzone(0.3, -0.2), 0.3);
        assert_eq!(apply_deadzone(0.3, f32::NAN), 0.3);
        assert_eq!(apply_deadzone(0.99, 1.0), 0.0);
        assert_eq!(apply_deadzone(f32::NAN, 0.1), 0.0);
    }

    #[test]
    fn axis_clamping_limits_autonomous_outputs() {
        let axes = StickAxes::new(0.8, -0.6, 0.2, -0.35);
        let clamped = axes.clamped(0.35);
        assert!(approx_eq(clamped.roll(), 0.35));
        assert!(approx_eq(clamped.pitch(), -0.35));
        assert!(approx_eq(clamped.throttle(), 0.2));
        assert!(approx_eq(clamped.yaw(), -0.35));

        assert!(axes.clamped(0.0).is_neutral());
        assert!(axes.clamped(-0.5).is_neutral());
        assert!(axes.clamped(f32::NAN).is_neutral());
    }

    #[test]
    fn speed_tiers_scale_roll_and_pitch_only() {
        let raw = StickAxes::new(0.8, -0.6, 0.9, -0.7);

        let low = raw.scaled_for_speed(SpeedTier::Low);
        assert!(approx_eq(low.roll(), 0.8 * 0.55));
        assert!(approx_eq(low.pitch(), -0.6 * 0.55));
        assert_eq!(low.throttle(), 0.9);
        assert_eq!(low.yaw(), -0.7);

        let med = raw.scaled_for_speed(SpeedTier::Medium);
        assert!(approx_eq(med.roll(), 0.8 * 0.75));
        assert!(approx_eq(med.pitch(), -0.6 * 0.75));
        assert_eq!(med.throttle(), 0.9);
        assert_eq!(med.yaw(), -0.7);

        let high = raw.scaled_for_speed(SpeedTier::High);
        assert_eq!(high, raw);
    }

    #[test]
    fn speed_tier_bounds_stay_in_0_to_2() {
        assert_eq!(SpeedTier::default(), SpeedTier::Medium);
        assert_eq!(SpeedTier::from_index_clamped(-5), SpeedTier::Low);
        assert_eq!(SpeedTier::from_index_clamped(0), SpeedTier::Low);
        assert_eq!(SpeedTier::from_index_clamped(1), SpeedTier::Medium);
        assert_eq!(SpeedTier::from_index_clamped(2), SpeedTier::High);
        assert_eq!(SpeedTier::from_index_clamped(99), SpeedTier::High);

        assert_eq!(SpeedTier::try_from(0), Ok(SpeedTier::Low));
        assert_eq!(SpeedTier::try_from(1), Ok(SpeedTier::Medium));
        assert_eq!(SpeedTier::try_from(2), Ok(SpeedTier::High));
        assert!(SpeedTier::try_from(3).is_err());

        assert_eq!(serde_json::to_string(&SpeedTier::Low).unwrap(), "0");
        assert_eq!(
            serde_json::from_str::<SpeedTier>("2").unwrap(),
            SpeedTier::High
        );
        assert!(serde_json::from_str::<SpeedTier>("3").is_err());
    }

    #[test]
    fn camera_tilt_state_stays_in_0_1_2() {
        assert_eq!(CameraTiltState::default(), CameraTiltState::Neutral);
        assert_eq!(CameraTiltState::Neutral.as_u8(), 0);
        assert_eq!(CameraTiltState::Down.as_u8(), 1);
        assert_eq!(CameraTiltState::Up.as_u8(), 2);

        assert_eq!(
            CameraTiltState::from_raw_clamped(-10),
            CameraTiltState::Neutral
        );
        assert_eq!(
            CameraTiltState::from_raw_clamped(0),
            CameraTiltState::Neutral
        );
        assert_eq!(CameraTiltState::from_raw_clamped(1), CameraTiltState::Down);
        assert_eq!(CameraTiltState::from_raw_clamped(2), CameraTiltState::Up);
        assert_eq!(CameraTiltState::from_raw_clamped(42), CameraTiltState::Up);

        assert_eq!(CameraTiltState::try_from(0), Ok(CameraTiltState::Neutral));
        assert_eq!(CameraTiltState::try_from(1), Ok(CameraTiltState::Down));
        assert_eq!(CameraTiltState::try_from(2), Ok(CameraTiltState::Up));
        assert!(CameraTiltState::try_from(3).is_err());
        assert!(CameraTiltState::try_from(u8::MAX).is_err());

        assert_eq!(serde_json::to_string(&CameraTiltState::Up).unwrap(), "2");
        assert_eq!(
            serde_json::from_str::<CameraTiltState>("1").unwrap(),
            CameraTiltState::Down
        );
        assert!(serde_json::from_str::<CameraTiltState>("3").is_err());
    }

    #[test]
    fn flight_command_estop_forces_neutral_effective_axes() {
        let cmd = FlightCommand {
            axes: StickAxes::new(0.5, 0.5, 0.5, 0.5),
            speed_tier: SpeedTier::High,
            camera_tilt: CameraTiltState::Up,
            flags: ControlFlags {
                emergency_stop: true,
                ..ControlFlags::default()
            },
        };
        assert!(cmd.effective_axes().is_neutral());
        assert!(
            FlightCommand::emergency_stop()
                .effective_axes()
                .is_neutral()
        );
    }
}
