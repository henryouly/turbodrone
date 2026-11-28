//! Virtual drone simulator crate (`SimulatorTransport` and simulated `VideoSource`).
//!
//! Full kinematic simulation and fixture/webcam video sources are implemented in Phase 1.2.

pub use drone_core::{
    CameraTiltState, FlightCommand, FlightTransport, SpeedTier, StickAxes, VideoSource,
};

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reexports_core_control_defaults() {
        let cmd = FlightCommand::neutral();
        assert!(cmd.axes.is_neutral());
        assert_eq!(cmd.speed_tier, SpeedTier::Medium);
        assert_eq!(cmd.camera_tilt, CameraTiltState::Neutral);
    }
}
