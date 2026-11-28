//! Integration tests for Phase 1.2 Virtual Drone Simulator (`drone-sim`).

use std::path::PathBuf;
use std::time::{Duration, Instant};

use drone_core::{
    CameraTiltState, ControlFlags, FlightCommand, FlightTransport, PixelFormat, SpeedTier,
    StickAxes, TransportError, VideoError, VideoSource,
};
use drone_sim::{
    Mp4VideoConfig, Mp4VideoSource, SimPhysicsConfig, SimulatorTransport, SyntheticVideoSource,
};

fn fixture_mp4_path() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../..")
        .join("tests/fixtures/sim_test_10s.mp4")
}

#[tokio::test]
async fn simulator_transport_scripted_flight_sequence() {
    let mut sim = SimulatorTransport::new(SimPhysicsConfig::default());
    assert!(!sim.is_connected());
    assert!(matches!(
        sim.send_command(&FlightCommand::neutral()).await,
        Err(TransportError::NotConnected)
    ));

    sim.connect().await.expect("connect succeeds");
    assert!(sim.is_connected());

    // 1. Takeoff
    let takeoff_cmd = FlightCommand {
        flags: ControlFlags {
            takeoff: true,
            ..ControlFlags::default()
        },
        ..FlightCommand::default()
    };
    sim.send_command(&takeoff_cmd).await.expect("takeoff");
    sim.step(0.04);
    let s1 = sim.state();
    assert!(s1.airborne);
    assert!(s1.z > 1.0, "expected hover altitude > 1.0 m, got {}", s1.z);

    // 2. Pitch forward for 1.0 s (25 ticks at 40 ms)
    let pitch_cmd = FlightCommand {
        axes: StickAxes::new(0.0, 1.0, 0.0, 0.0),
        speed_tier: SpeedTier::Medium,
        ..FlightCommand::default()
    };
    for _ in 0..25 {
        sim.send_command(&pitch_cmd).await.expect("pitch");
        sim.step(0.04);
    }
    let s2 = sim.state();
    assert!(s2.y > 0.5, "expected forward +y movement, got {}", s2.y);
    assert!(
        s2.x.abs() < 1e-3,
        "expected minimal lateral x drift, got {}",
        s2.x
    );

    // 3. Yaw right for 0.5 s + camera tilt up
    let yaw_tilt_cmd = FlightCommand {
        axes: StickAxes::new(0.0, 0.0, 0.0, 1.0),
        camera_tilt: CameraTiltState::Up,
        ..FlightCommand::default()
    };
    for _ in 0..13 {
        sim.send_command(&yaw_tilt_cmd).await.expect("yaw+tilt");
        sim.step(0.04);
    }
    let s3 = sim.state();
    assert!(
        s3.yaw_deg > 10.0,
        "expected positive clockwise yaw_deg, got {}",
        s3.yaw_deg
    );
    assert!(
        s3.camera_tilt_deg > 2.0 && s3.camera_tilt_deg <= 10.0,
        "expected camera tilt up within (2, 10], got {}",
        s3.camera_tilt_deg
    );

    // 4. Land
    let land_cmd = FlightCommand {
        flags: ControlFlags {
            land: true,
            ..ControlFlags::default()
        },
        ..FlightCommand::default()
    };
    sim.send_command(&land_cmd).await.expect("land");
    sim.step(0.04);
    let s4 = sim.state();
    assert!(!s4.airborne);
    assert_eq!(s4.z, 0.0);

    sim.disconnect().await.expect("disconnect");
    assert!(!sim.is_connected());
}

#[tokio::test]
async fn simulator_transport_estop_locks_out_until_reset() {
    let mut sim = SimulatorTransport::new(SimPhysicsConfig::default());
    sim.connect().await.expect("connect");

    let takeoff = FlightCommand {
        flags: ControlFlags {
            takeoff: true,
            ..ControlFlags::default()
        },
        ..FlightCommand::default()
    };
    sim.send_command(&takeoff).await.expect("takeoff");
    sim.step(0.04);
    assert!(sim.state().airborne);

    // Trigger E-Stop
    sim.send_command(&FlightCommand::emergency_stop())
        .await
        .expect("estop");
    sim.step(0.04);
    let stopped = sim.state();
    assert!(stopped.emergency_stopped);
    assert!(!stopped.airborne);
    assert!(stopped.axes.is_neutral());
    assert_eq!(stopped.z, 0.0);

    // Attempting takeoff while E-Stop is latched must not take off
    sim.send_command(&takeoff)
        .await
        .expect("ignored during estop");
    sim.step(0.04);
    assert!(!sim.state().airborne);
    assert!(sim.state().emergency_stopped);

    // Explicit reset clears lockout
    sim.reset_estop();
    assert!(!sim.state().emergency_stopped);
    sim.send_command(&takeoff)
        .await
        .expect("takeoff after reset");
    sim.step(0.04);
    assert!(sim.state().airborne);
}

#[tokio::test]
async fn mp4_video_source_plays_10s_fixture_monotonically() {
    let path = fixture_mp4_path();
    assert!(path.exists(), "missing test fixture at {}", path.display());

    let mut source = Mp4VideoSource::new(Mp4VideoConfig {
        path,
        width: 1280,
        height: 720,
        fps: 30,
        loop_playback: false,
        realtime_pacing: false,
    });

    assert!(!source.is_running());
    assert!(matches!(
        source.next_frame().await,
        Err(VideoError::NotStarted)
    ));

    source.start().await.expect("start mp4 source");
    assert!(source.is_running());

    let expected_len = 1280 * 720 * 3;
    let mut last_id = 0_u64;
    let mut count = 0_u64;
    let started = Instant::now();

    loop {
        match source.next_frame().await {
            Ok(frame) => {
                assert!(
                    frame.frame_id > last_id,
                    "frame_id must increase monotonically"
                );
                last_id = frame.frame_id;
                assert_eq!(frame.width, 1280);
                assert_eq!(frame.height, 720);
                assert_eq!(frame.format, PixelFormat::Rgb24);
                assert_eq!(frame.data.len(), expected_len);
                count += 1;
            }
            Err(VideoError::EndOfStream) => break,
            Err(err) => panic!("unexpected video error: {err}"),
        }
    }

    assert!(
        (295..=305).contains(&count),
        "expected ~300 frames for 10s @ 30fps fixture, got {count} in {:?}",
        started.elapsed()
    );

    source.stop().await.expect("stop mp4 source");
    assert!(!source.is_running());
}

#[tokio::test]
async fn synthetic_video_source_paces_and_increments_frame_id() {
    let mut source = SyntheticVideoSource::new(320, 180, 60);
    source.start().await.expect("start synthetic");

    let start = Instant::now();
    let f1 = source.next_frame().await.expect("frame 1");
    let f2 = source.next_frame().await.expect("frame 2");
    let f3 = source.next_frame().await.expect("frame 3");
    assert_eq!(f1.frame_id, 1);
    assert_eq!(f2.frame_id, 2);
    assert_eq!(f3.frame_id, 3);
    assert_ne!(f1.data, f2.data, "animated frames should differ");
    assert!(start.elapsed() >= Duration::from_millis(20));

    source.stop().await.expect("stop synthetic");
}

#[tokio::test]
async fn simulator_transport_guards_invalid_config_large_dt_and_yaw_bounds() {
    let bad_cfg = SimPhysicsConfig {
        camera_tilt_min_deg: 20.0,
        camera_tilt_max_deg: 10.0,
        max_altitude_m: -5.0,
        ..SimPhysicsConfig::default()
    };
    let mut sim = SimulatorTransport::new(bad_cfg);
    sim.connect().await.expect("connect");

    // Grounded send_command must keep reported axes neutral.
    sim.send_command(&FlightCommand {
        axes: StickAxes::new(0.8, 0.8, 0.8, 0.8),
        ..FlightCommand::default()
    })
    .await
    .expect("grounded cmd");
    assert!(sim.state().axes.is_neutral());

    // Takeoff and apply tiny negative yaw -> yaw_deg must stay strictly in [0.0, 360.0).
    sim.send_command(&FlightCommand {
        flags: ControlFlags {
            takeoff: true,
            ..ControlFlags::default()
        },
        axes: StickAxes::new(0.0, 0.0, 0.0, -1e-6),
        ..FlightCommand::default()
    })
    .await
    .expect("takeoff");
    sim.step(0.04);
    let s = sim.state();
    assert!((0.0..360.0).contains(&s.yaw_deg), "yaw_deg={}", s.yaw_deg);

    // Huge finite dt_secs must never poison pose or yaw with NaN/Inf.
    sim.step(1e37);
    let s2 = sim.state();
    assert!(s2.x.is_finite() && s2.y.is_finite() && s2.z.is_finite());
    assert!(s2.yaw_deg.is_finite() && (0.0..360.0).contains(&s2.yaw_deg));
}

#[tokio::test]
async fn mp4_video_source_rejects_zero_dimensions() {
    let mut source = Mp4VideoSource::new(Mp4VideoConfig {
        path: fixture_mp4_path(),
        width: 0,
        height: 720,
        fps: 30,
        loop_playback: false,
        realtime_pacing: false,
    });
    assert!(matches!(source.start().await, Err(VideoError::Codec(_))));
}
