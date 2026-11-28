//! Virtual 2D/3D kinematic drone transport (`SimulatorTransport`).

use std::sync::{Arc, Mutex};

use async_trait::async_trait;
use drone_core::{
    CameraTiltState, FlightCommand, FlightTransport, SpeedTier, StickAxes, TransportError,
};
use serde::{Deserialize, Serialize};

/// Tunable kinematic parameters for [`SimulatorTransport`].
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct SimPhysicsConfig {
    /// Maximum horizontal speed (m/s) at full stick and [`SpeedTier::High`].
    pub max_horizontal_speed_mps: f32,
    /// Maximum vertical climb/descent speed (m/s).
    pub max_vertical_speed_mps: f32,
    /// Maximum yaw rate (deg/s).
    pub max_yaw_rate_dps: f32,
    /// First-order horizontal velocity lag time constant (s).
    pub velocity_tau_s: f32,
    /// First-order yaw-rate lag time constant (s).
    pub yaw_tau_s: f32,
    /// Default optical-flow hover altitude reached on takeoff (m).
    pub hover_altitude_m: f32,
    /// Ceiling altitude (m).
    pub max_altitude_m: f32,
    /// Momentary camera tilt servo rate (deg/s).
    pub camera_tilt_rate_dps: f32,
    /// Minimum camera tilt angle (deg, pointing down).
    pub camera_tilt_min_deg: f32,
    /// Maximum camera tilt angle (deg, pointing up).
    pub camera_tilt_max_deg: f32,
}

impl Default for SimPhysicsConfig {
    fn default() -> Self {
        Self {
            max_horizontal_speed_mps: 1.2,
            max_vertical_speed_mps: 0.6,
            max_yaw_rate_dps: 90.0,
            velocity_tau_s: 0.20,
            yaw_tau_s: 0.12,
            hover_altitude_m: 1.35,
            max_altitude_m: 5.0,
            camera_tilt_rate_dps: 22.0,
            camera_tilt_min_deg: -45.0,
            camera_tilt_max_deg: 10.0,
        }
    }
}

/// Snapshot of the simulated drone's kinematic and control state.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct SimDroneState {
    pub connected: bool,
    pub airborne: bool,
    pub emergency_stopped: bool,
    /// World X position in meters (+right when yaw = 0°).
    pub x: f32,
    /// World Y position in meters (+forward when yaw = 0°).
    pub y: f32,
    /// World altitude in meters (`0.0` on ground).
    pub z: f32,
    /// Heading in degrees `[0.0, 360.0)`, clockwise positive.
    pub yaw_deg: f32,
    /// Body-frame forward velocity (m/s).
    pub vx_body: f32,
    /// Body-frame lateral velocity (m/s).
    pub vy_body: f32,
    /// Vertical velocity (m/s).
    pub vz: f32,
    /// Current yaw angular velocity (deg/s).
    pub yaw_rate_dps: f32,
    /// Current virtual camera tilt angle in degrees.
    pub camera_tilt_deg: f32,
    /// Last commanded camera tilt state (`0 = neutral`, `1 = down`, `2 = up`).
    pub camera_tilt_state: CameraTiltState,
    /// Active speed tier (`0..=2`).
    pub speed_tier: SpeedTier,
    /// Effective axes applied on the most recent command.
    pub axes: StickAxes,
    /// Total number of control ticks integrated.
    pub tick_count: u64,
}

impl Default for SimDroneState {
    fn default() -> Self {
        Self {
            connected: false,
            airborne: false,
            emergency_stopped: false,
            x: 0.0,
            y: 0.0,
            z: 0.0,
            yaw_deg: 0.0,
            vx_body: 0.0,
            vy_body: 0.0,
            vz: 0.0,
            yaw_rate_dps: 0.0,
            camera_tilt_deg: 0.0,
            camera_tilt_state: CameraTiltState::Neutral,
            speed_tier: SpeedTier::Medium,
            axes: StickAxes::NEUTRAL,
            tick_count: 0,
        }
    }
}

struct SimInner {
    state: SimDroneState,
    last_command: FlightCommand,
}

/// Thread-safe virtual drone implementing [`FlightTransport`].
#[derive(Clone)]
pub struct SimulatorTransport {
    config: SimPhysicsConfig,
    inner: Arc<Mutex<SimInner>>,
}

impl SimulatorTransport {
    /// Creates a new disconnected simulator transport with the given physics profile.
    ///
    /// Invalid or non-finite configuration bounds are normalized to safe defaults so
    /// [`Self::step`] can never panic on `.clamp()`.
    pub fn new(config: SimPhysicsConfig) -> Self {
        let defaults = SimPhysicsConfig::default();
        let finite_pos = |v: f32, fallback: f32| {
            if v.is_finite() && v > 0.0 {
                v
            } else {
                fallback
            }
        };
        let mut tilt_min = if config.camera_tilt_min_deg.is_finite() {
            config.camera_tilt_min_deg
        } else {
            defaults.camera_tilt_min_deg
        };
        let mut tilt_max = if config.camera_tilt_max_deg.is_finite() {
            config.camera_tilt_max_deg
        } else {
            defaults.camera_tilt_max_deg
        };
        if tilt_min > tilt_max {
            std::mem::swap(&mut tilt_min, &mut tilt_max);
        }
        let max_altitude_m = if config.max_altitude_m.is_finite() && config.max_altitude_m >= 0.0 {
            config.max_altitude_m
        } else {
            defaults.max_altitude_m
        };
        let hover_altitude_m = if config.hover_altitude_m.is_finite() {
            config.hover_altitude_m.clamp(0.0, max_altitude_m)
        } else {
            defaults.hover_altitude_m.min(max_altitude_m)
        };

        let sanitized = SimPhysicsConfig {
            max_horizontal_speed_mps: finite_pos(
                config.max_horizontal_speed_mps,
                defaults.max_horizontal_speed_mps,
            ),
            max_vertical_speed_mps: finite_pos(
                config.max_vertical_speed_mps,
                defaults.max_vertical_speed_mps,
            ),
            max_yaw_rate_dps: finite_pos(config.max_yaw_rate_dps, defaults.max_yaw_rate_dps),
            velocity_tau_s: finite_pos(config.velocity_tau_s, defaults.velocity_tau_s),
            yaw_tau_s: finite_pos(config.yaw_tau_s, defaults.yaw_tau_s),
            hover_altitude_m,
            max_altitude_m,
            camera_tilt_rate_dps: finite_pos(
                config.camera_tilt_rate_dps,
                defaults.camera_tilt_rate_dps,
            ),
            camera_tilt_min_deg: tilt_min,
            camera_tilt_max_deg: tilt_max,
        };

        Self {
            config: sanitized,
            inner: Arc::new(Mutex::new(SimInner {
                state: SimDroneState::default(),
                last_command: FlightCommand::neutral(),
            })),
        }
    }

    /// Returns a consistent snapshot of the current simulated drone state.
    pub fn state(&self) -> SimDroneState {
        self.inner.lock().expect("simulator mutex poisoned").state
    }

    /// Clears a latched emergency-stop lockout so the drone can be armed/flown again.
    pub fn reset_estop(&self) {
        let mut guard = self.inner.lock().expect("simulator mutex poisoned");
        guard.state.emergency_stopped = false;
        guard.last_command = FlightCommand::neutral();
    }

    /// Advances the simulated kinematics by `dt_secs` seconds (clamped to `<= 1.0 s` per step).
    pub fn step(&self, dt_secs: f32) {
        if !dt_secs.is_finite() || dt_secs <= 0.0 {
            return;
        }
        let dt = dt_secs.min(1.0);
        let mut guard = self.inner.lock().expect("simulator mutex poisoned");
        let cmd = guard.last_command;
        let state = &mut guard.state;

        state.tick_count = state.tick_count.saturating_add(1);

        if state.emergency_stopped {
            state.airborne = false;
            state.vx_body = 0.0;
            state.vy_body = 0.0;
            state.vz = 0.0;
            state.yaw_rate_dps = 0.0;
            state.z = 0.0;
            state.axes = StickAxes::NEUTRAL;
            return;
        }

        // Camera tilt servo works on the ground or in flight.
        let tilt_dir = match cmd.camera_tilt {
            CameraTiltState::Up => 1.0_f32,
            CameraTiltState::Down => -1.0_f32,
            CameraTiltState::Neutral => 0.0_f32,
        };
        state.camera_tilt_deg =
            (state.camera_tilt_deg + tilt_dir * self.config.camera_tilt_rate_dps * dt).clamp(
                self.config.camera_tilt_min_deg,
                self.config.camera_tilt_max_deg,
            );
        state.camera_tilt_state = cmd.camera_tilt;
        state.speed_tier = cmd.speed_tier;

        if !state.airborne {
            state.vx_body = 0.0;
            state.vy_body = 0.0;
            state.vz = 0.0;
            state.yaw_rate_dps = 0.0;
            state.z = 0.0;
            state.axes = StickAxes::NEUTRAL;
            return;
        }

        let effective = cmd.effective_axes();
        state.axes = effective;

        let alpha_v = (dt / self.config.velocity_tau_s.max(dt)).clamp(0.0, 1.0);
        let alpha_w = (dt / self.config.yaw_tau_s.max(dt)).clamp(0.0, 1.0);

        let target_lateral = effective.roll() * self.config.max_horizontal_speed_mps;
        let target_forward = effective.pitch() * self.config.max_horizontal_speed_mps;
        let target_vertical = effective.throttle() * self.config.max_vertical_speed_mps;
        let target_yaw_rate = effective.yaw() * self.config.max_yaw_rate_dps;

        state.vx_body += alpha_v * (target_lateral - state.vx_body);
        state.vy_body += alpha_v * (target_forward - state.vy_body);
        state.vz += alpha_v * (target_vertical - state.vz);
        state.yaw_rate_dps += alpha_w * (target_yaw_rate - state.yaw_rate_dps);

        let mut next_yaw = (state.yaw_deg + state.yaw_rate_dps * dt).rem_euclid(360.0);
        if !next_yaw.is_finite() || next_yaw >= 360.0 {
            next_yaw = 0.0;
        }
        state.yaw_deg = next_yaw;

        let yaw_rad = state.yaw_deg.to_radians();
        let sin_y = yaw_rad.sin();
        let cos_y = yaw_rad.cos();

        // Body-frame (vx = right, vy = forward) rotated into world-frame (x = east, y = north).
        let east_vel = state.vx_body * cos_y + state.vy_body * sin_y;
        let north_vel = -state.vx_body * sin_y + state.vy_body * cos_y;

        let next_x = state.x + east_vel * dt;
        let next_y = state.y + north_vel * dt;
        if next_x.is_finite() {
            state.x = next_x;
        }
        if next_y.is_finite() {
            state.y = next_y;
        }
        state.z = (state.z + state.vz * dt).clamp(0.0, self.config.max_altitude_m);
    }
}

#[async_trait]
impl FlightTransport for SimulatorTransport {
    fn name(&self) -> &'static str {
        "sim"
    }

    async fn connect(&mut self) -> Result<(), TransportError> {
        let mut guard = self.inner.lock().expect("simulator mutex poisoned");
        guard.state.connected = true;
        Ok(())
    }

    async fn send_command(&self, command: &FlightCommand) -> Result<(), TransportError> {
        let mut guard = self.inner.lock().expect("simulator mutex poisoned");
        if !guard.state.connected {
            return Err(TransportError::NotConnected);
        }

        if command.flags.emergency_stop {
            guard.state.emergency_stopped = true;
            guard.state.airborne = false;
            guard.state.vx_body = 0.0;
            guard.state.vy_body = 0.0;
            guard.state.vz = 0.0;
            guard.state.yaw_rate_dps = 0.0;
            guard.state.z = 0.0;
            guard.state.axes = StickAxes::NEUTRAL;
            guard.last_command = FlightCommand::emergency_stop();
            return Ok(());
        }

        if guard.state.emergency_stopped {
            return Ok(());
        }

        if command.flags.land {
            guard.state.airborne = false;
            guard.state.vx_body = 0.0;
            guard.state.vy_body = 0.0;
            guard.state.vz = 0.0;
            guard.state.yaw_rate_dps = 0.0;
            guard.state.z = 0.0;
        } else if command.flags.takeoff && !guard.state.airborne {
            guard.state.airborne = true;
            guard.state.z = self.config.hover_altitude_m;
        }

        guard.state.speed_tier = command.speed_tier;
        guard.state.camera_tilt_state = command.camera_tilt;
        guard.state.axes = if guard.state.airborne {
            command.effective_axes()
        } else {
            StickAxes::NEUTRAL
        };

        // Store command with one-shot flags cleared so subsequent step() calls
        // don't re-trigger takeoff/land.
        let mut latched = *command;
        latched.flags.takeoff = false;
        latched.flags.land = false;
        latched.flags.calibrate = false;
        guard.last_command = latched;
        Ok(())
    }

    async fn disconnect(&mut self) -> Result<(), TransportError> {
        let mut guard = self.inner.lock().expect("simulator mutex poisoned");
        guard.state.connected = false;
        guard.state.airborne = false;
        guard.state.vx_body = 0.0;
        guard.state.vy_body = 0.0;
        guard.state.vz = 0.0;
        guard.state.yaw_rate_dps = 0.0;
        guard.state.axes = StickAxes::NEUTRAL;
        Ok(())
    }

    fn is_connected(&self) -> bool {
        self.inner
            .lock()
            .expect("simulator mutex poisoned")
            .state
            .connected
    }
}
