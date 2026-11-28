//! Virtual drone simulator crate (`SimulatorTransport` and simulated `VideoSource`s).

pub mod transport;
pub mod video;

pub use drone_core::{
    CameraTiltState, FlightCommand, FlightTransport, SpeedTier, StickAxes, VideoSource,
};
pub use transport::{SimDroneState, SimPhysicsConfig, SimulatorTransport};
pub use video::{
    Mp4VideoConfig, Mp4VideoSource, SyntheticVideoSource, WebcamVideoConfig, WebcamVideoSource,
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
