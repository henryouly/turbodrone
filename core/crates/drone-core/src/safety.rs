//! Deterministic flight safety watchdogs enforced inside the Rust core.
//!
//! Covers:
//! - Instant `EStop` lockout requiring explicit `reset_estop()`
//! - Video-stall hover (`2.0 s`) and auto-land (`8.0 s`)
//! - Max flight-time timer (`300 s` default; warning at `80%`, auto-land at `100%`)
//! - WebSocket-disconnect hover (immediate) and auto-land (`10.0 s`)

use std::time::Duration;

use serde::{Deserialize, Serialize};
use tokio::time::Instant;

use crate::control::{ControlFlags, FlightCommand, StickAxes};

/// Tunable thresholds for [`SafetyWatchdog`].
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct SafetyConfig {
    /// Video stall duration before forcing safe hover (default `2.0 s`).
    pub video_stall_hover: Duration,
    /// Video stall duration before forcing automatic landing (default `8.0 s`).
    pub video_stall_land: Duration,
    /// Maximum continuous flight time before auto-landing (default `300 s` / 5 min).
    pub max_flight_time: Duration,
    /// Fraction of `max_flight_time` at which a warning is raised (default `0.80`).
    pub flight_time_warn_ratio: f32,
    /// Duration with zero WebSocket clients before auto-landing (default `10.0 s`).
    pub ws_disconnect_land: Duration,
    /// If `true`, closing all WebSocket clients does not force hover/land (unattended patrol).
    pub allow_unattended_patrol: bool,
}

impl Default for SafetyConfig {
    fn default() -> Self {
        Self {
            video_stall_hover: Duration::from_secs(2),
            video_stall_land: Duration::from_secs(8),
            max_flight_time: Duration::from_secs(300),
            flight_time_warn_ratio: 0.80,
            ws_disconnect_land: Duration::from_secs(10),
            allow_unattended_patrol: false,
        }
    }
}

/// Action required by the safety supervisor on the current control tick.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SafetyAction {
    /// Normal operation: pass operator/autonomous command through.
    PassThrough,
    /// Zero all pitch/roll/throttle/yaw sticks and hold hover.
    Hover,
    /// Force neutral sticks + `FLAG_LAND`.
    Land,
    /// Latched emergency stop: force neutral sticks + reject commands until explicit reset.
    EStopLocked,
}

/// Active safety warnings surfaced on `/ws/telemetry`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum WatchdogWarning {
    EStopLocked,
    VideoStallHover,
    VideoStallAutoLand,
    FlightTimerWarning,
    FlightTimerAutoLand,
    WsDisconnectHover,
    WsDisconnectAutoLand,
}

/// Snapshot of the watchdog evaluation for a control tick.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SafetyStatus {
    pub action: SafetyAction,
    pub estop_locked: bool,
    pub flight_timer_s: f32,
    pub video_stalled: bool,
    pub warnings: Vec<WatchdogWarning>,
}

/// Stateful flight safety watchdog using `tokio::time::Instant` (compatible with `tokio::time::pause()`).
#[derive(Debug, Clone)]
pub struct SafetyWatchdog {
    config: SafetyConfig,
    estop_locked: bool,
    airborne_since: Option<Instant>,
    last_video_frame: Option<Instant>,
    ws_client_count: usize,
    ws_disconnected_since: Option<Instant>,
}

impl SafetyWatchdog {
    /// Creates a new idle watchdog with the given configuration.
    pub fn new(config: SafetyConfig) -> Self {
        Self {
            config,
            estop_locked: false,
            airborne_since: None,
            last_video_frame: None,
            ws_client_count: 0,
            ws_disconnected_since: None,
        }
    }

    /// Triggers instant emergency-stop lockout until [`Self::reset_estop`] is called.
    pub fn trigger_estop(&mut self) {
        self.estop_locked = true;
        self.airborne_since = None;
    }

    /// Clears a latched emergency-stop lockout.
    pub fn reset_estop(&mut self) {
        self.estop_locked = false;
    }

    /// Returns `true` when emergency stop is latched.
    pub const fn is_estop_locked(&self) -> bool {
        self.estop_locked
    }

    /// Updates airborne state (starting or resetting the max flight-time timer).
    pub fn set_airborne(&mut self, airborne: bool, now: Instant) {
        if airborne {
            if self.airborne_since.is_none() {
                self.airborne_since = Some(now);
            }
            if self.last_video_frame.is_none() {
                self.last_video_frame = Some(now);
            }
            if self.ws_client_count == 0 && self.ws_disconnected_since.is_none() {
                self.ws_disconnected_since = Some(now);
            }
        } else {
            self.airborne_since = None;
            self.ws_disconnected_since = None;
        }
    }

    /// Records arrival of a fresh video frame, resetting the video-stall timer.
    pub fn record_video_frame(&mut self, now: Instant) {
        self.last_video_frame = Some(now);
    }

    /// Updates the number of active operator WebSocket clients.
    pub fn set_ws_client_count(&mut self, count: usize, now: Instant) {
        let prev = self.ws_client_count;
        self.ws_client_count = count;
        if count > 0 {
            self.ws_disconnected_since = None;
        } else if (prev > 0 || self.airborne_since.is_some())
            && self.ws_disconnected_since.is_none()
        {
            self.ws_disconnected_since = Some(now);
        }
    }

    /// Evaluates all safety watchdogs at `now` and returns the required action + warnings.
    pub fn evaluate(&self, now: Instant) -> SafetyStatus {
        let mut warnings = Vec::new();

        if self.estop_locked {
            warnings.push(WatchdogWarning::EStopLocked);
            return SafetyStatus {
                action: SafetyAction::EStopLocked,
                estop_locked: true,
                flight_timer_s: 0.0,
                video_stalled: false,
                warnings,
            };
        }

        let Some(airborne_since) = self.airborne_since else {
            return SafetyStatus {
                action: SafetyAction::PassThrough,
                estop_locked: false,
                flight_timer_s: 0.0,
                video_stalled: false,
                warnings,
            };
        };

        let mut action = SafetyAction::PassThrough;
        let mut video_stalled = false;

        // 1. Video-stall watchdog (2.0 s hover, 8.0 s auto-land).
        let video_ref = self.last_video_frame.unwrap_or(airborne_since);
        let video_age = now.saturating_duration_since(video_ref);
        if video_age >= self.config.video_stall_land {
            video_stalled = true;
            warnings.push(WatchdogWarning::VideoStallAutoLand);
            action = SafetyAction::Land;
        } else if video_age >= self.config.video_stall_hover {
            video_stalled = true;
            warnings.push(WatchdogWarning::VideoStallHover);
            if action == SafetyAction::PassThrough {
                action = SafetyAction::Hover;
            }
        }

        // 2. Max flight-time timer (80% warning, 100% auto-land).
        let flight_elapsed = now.saturating_duration_since(airborne_since);
        let flight_timer_s = flight_elapsed.as_secs_f32();
        let max_s = self.config.max_flight_time.as_secs_f32().max(1.0);
        if flight_elapsed >= self.config.max_flight_time {
            warnings.push(WatchdogWarning::FlightTimerAutoLand);
            action = SafetyAction::Land;
        } else if flight_timer_s >= max_s * self.config.flight_time_warn_ratio {
            warnings.push(WatchdogWarning::FlightTimerWarning);
        }

        // 3. WebSocket-disconnect deadman policy (immediate hover, 10 s auto-land).
        if !self.config.allow_unattended_patrol && self.ws_client_count == 0 {
            let dc_since = self.ws_disconnected_since.unwrap_or(airborne_since);
            let dc_elapsed = now.saturating_duration_since(dc_since);
            if dc_elapsed >= self.config.ws_disconnect_land {
                warnings.push(WatchdogWarning::WsDisconnectAutoLand);
                action = SafetyAction::Land;
            } else {
                warnings.push(WatchdogWarning::WsDisconnectHover);
                if action == SafetyAction::PassThrough {
                    action = SafetyAction::Hover;
                }
            }
        }

        SafetyStatus {
            action,
            estop_locked: false,
            flight_timer_s,
            video_stalled,
            warnings,
        }
    }

    /// Applies the evaluated safety action to an outgoing [`FlightCommand`].
    pub fn apply(&self, desired: &FlightCommand, now: Instant) -> (FlightCommand, SafetyStatus) {
        let status = self.evaluate(now);
        let effective = match status.action {
            SafetyAction::PassThrough => *desired,
            SafetyAction::Hover => FlightCommand {
                axes: StickAxes::NEUTRAL,
                speed_tier: desired.speed_tier,
                camera_tilt: desired.camera_tilt,
                flags: ControlFlags {
                    land: desired.flags.land,
                    emergency_stop: desired.flags.emergency_stop,
                    ..ControlFlags::default()
                },
            },
            SafetyAction::Land => FlightCommand {
                axes: StickAxes::NEUTRAL,
                speed_tier: desired.speed_tier,
                camera_tilt: desired.camera_tilt,
                flags: ControlFlags {
                    land: true,
                    ..ControlFlags::default()
                },
            },
            SafetyAction::EStopLocked => FlightCommand::emergency_stop(),
        };
        (effective, status)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test(start_paused = true)]
    async fn estop_lockout_rejects_commands_until_explicit_reset() {
        let mut wd = SafetyWatchdog::new(SafetyConfig::default());
        let now = Instant::now();
        wd.set_ws_client_count(1, now);
        wd.set_airborne(true, now);

        wd.trigger_estop();
        assert!(wd.is_estop_locked());

        let takeoff_cmd = FlightCommand {
            axes: StickAxes::new(0.5, 0.5, 0.5, 0.5),
            flags: ControlFlags {
                takeoff: true,
                ..ControlFlags::default()
            },
            ..FlightCommand::default()
        };
        let (out, status) = wd.apply(&takeoff_cmd, Instant::now());
        assert_eq!(status.action, SafetyAction::EStopLocked);
        assert!(out.axes.is_neutral());
        assert!(!out.flags.takeoff);
        assert!(out.flags.emergency_stop);

        // Explicit reset restores normal pass-through.
        wd.reset_estop();
        assert!(!wd.is_estop_locked());
        let (out2, status2) = wd.apply(&takeoff_cmd, Instant::now());
        assert_eq!(status2.action, SafetyAction::PassThrough);
        assert!(out2.flags.takeoff);
    }

    #[tokio::test(start_paused = true)]
    async fn video_stall_triggers_hover_at_2s_and_land_at_8s() {
        let mut wd = SafetyWatchdog::new(SafetyConfig::default());
        let t0 = Instant::now();
        wd.set_ws_client_count(1, t0);
        wd.record_video_frame(t0);
        wd.set_airborne(true, t0);

        let fly = FlightCommand {
            axes: StickAxes::new(0.0, 0.5, 0.0, 0.2),
            ..FlightCommand::default()
        };

        // At t = 1.9 s: still healthy.
        tokio::time::advance(Duration::from_millis(1900)).await;
        let (_, s1) = wd.apply(&fly, Instant::now());
        assert_eq!(s1.action, SafetyAction::PassThrough);

        // At t = 2.0 s: hover forced, axes zeroed.
        tokio::time::advance(Duration::from_millis(100)).await;
        let (cmd2, s2) = wd.apply(&fly, Instant::now());
        assert_eq!(s2.action, SafetyAction::Hover);
        assert!(s2.video_stalled);
        assert!(s2.warnings.contains(&WatchdogWarning::VideoStallHover));
        assert!(cmd2.axes.is_neutral());
        assert!(!cmd2.flags.land);

        // At t = 8.0 s: automatic landing triggered.
        tokio::time::advance(Duration::from_secs(6)).await;
        let (cmd3, s3) = wd.apply(&fly, Instant::now());
        assert_eq!(s3.action, SafetyAction::Land);
        assert!(s3.warnings.contains(&WatchdogWarning::VideoStallAutoLand));
        assert!(cmd3.axes.is_neutral());
        assert!(cmd3.flags.land);

        // Fresh video frame clears video stall.
        wd.record_video_frame(Instant::now());
        let (_, s4) = wd.apply(&fly, Instant::now());
        assert_eq!(s4.action, SafetyAction::PassThrough);
        assert!(!s4.video_stalled);
    }

    #[tokio::test(start_paused = true)]
    async fn flight_timer_warns_at_80_percent_and_lands_at_100_percent() {
        let mut wd = SafetyWatchdog::new(SafetyConfig::default());
        let t0 = Instant::now();
        wd.set_ws_client_count(1, t0);
        wd.set_airborne(true, t0);

        // Advance to 239 s (79.7%) while keeping video alive.
        tokio::time::advance(Duration::from_secs(239)).await;
        wd.record_video_frame(Instant::now());
        let s_before = wd.evaluate(Instant::now());
        assert_eq!(s_before.action, SafetyAction::PassThrough);
        assert_eq!(s_before.warnings, []);

        // Advance to 240 s (80%) -> warning raised, flight continues.
        tokio::time::advance(Duration::from_secs(1)).await;
        wd.record_video_frame(Instant::now());
        let s_warn = wd.evaluate(Instant::now());
        assert_eq!(s_warn.action, SafetyAction::PassThrough);
        assert!(
            s_warn
                .warnings
                .contains(&WatchdogWarning::FlightTimerWarning)
        );

        // Advance to 300 s (100%) -> auto-land triggered.
        tokio::time::advance(Duration::from_secs(60)).await;
        wd.record_video_frame(Instant::now());
        let (cmd_land, s_land) = wd.apply(&FlightCommand::neutral(), Instant::now());
        assert_eq!(s_land.action, SafetyAction::Land);
        assert!(
            s_land
                .warnings
                .contains(&WatchdogWarning::FlightTimerAutoLand)
        );
        assert!(cmd_land.flags.land);
    }

    #[tokio::test(start_paused = true)]
    async fn ws_disconnect_hovers_immediately_and_lands_after_10s() {
        let mut wd = SafetyWatchdog::new(SafetyConfig::default());
        let t0 = Instant::now();
        wd.set_ws_client_count(1, t0);
        wd.record_video_frame(t0);
        wd.set_airborne(true, t0);

        let fly = FlightCommand {
            axes: StickAxes::new(0.4, 0.4, 0.0, 0.0),
            ..FlightCommand::default()
        };

        // Disconnect all WS clients -> immediate hover.
        wd.set_ws_client_count(0, Instant::now());
        let (cmd1, s1) = wd.apply(&fly, Instant::now());
        assert_eq!(s1.action, SafetyAction::Hover);
        assert!(s1.warnings.contains(&WatchdogWarning::WsDisconnectHover));
        assert!(cmd1.axes.is_neutral());
        assert!(!cmd1.flags.land);

        // Advance 10 s (keeping video alive) -> automatic landing.
        tokio::time::advance(Duration::from_secs(10)).await;
        wd.record_video_frame(Instant::now());
        let (cmd2, s2) = wd.apply(&fly, Instant::now());
        assert_eq!(s2.action, SafetyAction::Land);
        assert!(s2.warnings.contains(&WatchdogWarning::WsDisconnectAutoLand));
        assert!(cmd2.flags.land);
    }
}
