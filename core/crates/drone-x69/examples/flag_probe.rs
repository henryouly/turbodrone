//! Phase 2.2 bench-test CLI for verifying Loiley X69 one-shot flags on physical hardware.
//!
//! Refuses to transmit unless `--allow-hardware-x69` is passed explicitly.
//! Always remove propellers or tether the drone before running bench tests.

use std::env;
use std::time::Duration;

use drone_core::{CameraTiltState, ControlFlags, FlightCommand, FlightTransport};
use drone_x69::{X69LgTransport, X69TransportConfig};

#[tokio::main]
async fn main() {
    let args: Vec<String> = env::args().collect();
    if !args.iter().any(|a| a == "--allow-hardware-x69") {
        eprintln!(
            "REFUSED: pass --allow-hardware-x69 after confirming props are removed/guarded and host is on X69 Wi-Fi (172.16.11.1)."
        );
        std::process::exit(2);
    }

    let action = args
        .iter()
        .skip(1)
        .find(|a| !a.starts_with("--"))
        .map_or("idle", String::as_str);

    let use_lewei = args.iter().any(|a| a == "--lewei" || a == "--raw");
    let config = if use_lewei {
        X69TransportConfig::lewei_default()
    } else {
        X69TransportConfig::default()
    };
    let target_addr = config.target_addr;
    let mut transport = X69LgTransport::new(config);
    transport.connect().await.expect("bind UDP socket");
    println!(
        "Connected ({}) to {} — sending '{action}' for 1.5s...",
        transport.name(),
        target_addr
    );

    let cmd = match action {
        "tilt-up" => FlightCommand {
            camera_tilt: CameraTiltState::Up,
            ..FlightCommand::neutral()
        },
        "tilt-down" => FlightCommand {
            camera_tilt: CameraTiltState::Down,
            ..FlightCommand::neutral()
        },
        "takeoff" => FlightCommand {
            flags: ControlFlags {
                takeoff: true,
                ..ControlFlags::default()
            },
            ..FlightCommand::neutral()
        },
        "land" => FlightCommand {
            flags: ControlFlags {
                land: true,
                ..ControlFlags::default()
            },
            ..FlightCommand::neutral()
        },
        "calibrate" => FlightCommand {
            flags: ControlFlags {
                calibrate: true,
                ..ControlFlags::default()
            },
            ..FlightCommand::neutral()
        },
        "estop" => FlightCommand::emergency_stop(),
        _ => FlightCommand::neutral(),
    };

    transport.send_command(&cmd).await.expect("send command");
    tokio::time::sleep(Duration::from_millis(1500)).await;
    transport
        .send_command(&FlightCommand::neutral())
        .await
        .expect("send neutral");
    tokio::time::sleep(Duration::from_millis(200)).await;
    transport.disconnect().await.expect("disconnect");
    println!("Done.");
}
