//! Surveillance drone core server binary.
//!
//! WebSocket video/telemetry/control hub and REST APIs are implemented starting in Phase 1.3.

use drone_core::FlightCommand;

fn main() {
    let default_cmd = FlightCommand::neutral();
    println!(
        "surveillance-drone server skeleton (speed_tier={}, tilt={})",
        default_cmd.speed_tier.as_u8(),
        default_cmd.camera_tilt.as_u8(),
    );
}
