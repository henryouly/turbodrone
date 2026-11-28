//! Phase 1.3 integration tests for the WebSocket video, telemetry, and control hub.

use std::time::{Duration, Instant};

use futures_util::{SinkExt, StreamExt};
use server::{ServerConfig, TelemetryPayload, spawn_server};
use tokio_tungstenite::connect_async;
use tokio_tungstenite::tungstenite::Message;

async fn recv_video_frame(
    ws: &mut (impl StreamExt<Item = Result<Message, tokio_tungstenite::tungstenite::Error>> + Unpin),
) -> (u64, Vec<u8>) {
    let msg = tokio::time::timeout(Duration::from_secs(3), ws.next())
        .await
        .expect("timed out waiting for video frame")
        .expect("video stream closed")
        .expect("video ws error");
    let data = match msg {
        Message::Binary(b) => b.to_vec(),
        other => panic!("expected binary JPEG frame, got {other:?}"),
    };
    assert!(data.len() > 12, "frame too short: {} bytes", data.len());
    let frame_id = u64::from_be_bytes(data[0..8].try_into().unwrap());
    let jpeg = data[8..].to_vec();
    assert_eq!(&jpeg[0..2], &[0xFF, 0xD8], "missing JPEG SOI marker");
    assert_eq!(
        &jpeg[jpeg.len() - 2..],
        &[0xFF, 0xD9],
        "missing JPEG EOI marker"
    );
    (frame_id, jpeg)
}

#[tokio::test]
async fn ws_hub_video_dropping_queue_and_control_telemetry_roundtrip() {
    let handle = spawn_server(ServerConfig::synthetic_for_test(320, 180, 30))
        .await
        .expect("spawn server");
    let addr = handle.addr;

    // 1. Connect 2 concurrent /ws/video clients.
    let video_url = format!("ws://{addr}/ws/video");
    let (mut client1, _) = connect_async(&video_url).await.expect("connect client1");
    let (mut client2, _) = connect_async(&video_url).await.expect("connect client2");

    let (id1_a, _) = recv_video_frame(&mut client1).await;
    let (id2_a, _) = recv_video_frame(&mut client2).await;
    assert!(id1_a >= 1);
    assert!(id2_a >= 1);

    // 2. Stall client #2 (stop reading from it completely) while client #1 keeps reading.
    // Client #1 must continue receiving fresh frames at full FPS (~30 FPS -> 15 frames in < 1.2s).
    let start = Instant::now();
    let mut prev_id = id1_a;
    for _ in 0..15 {
        let (fid, _) = recv_video_frame(&mut client1).await;
        assert!(
            fid > prev_id,
            "client1 frame_id must increase monotonically"
        );
        prev_id = fid;
    }
    assert!(
        start.elapsed() < Duration::from_millis(1500),
        "client1 was stalled by client2: {:?}",
        start.elapsed()
    );
    drop(client2);

    // 3. Connect /ws/telemetry and /ws/control and verify control -> telemetry < 100 ms.
    let (mut telemetry_ws, _) = connect_async(format!("ws://{addr}/ws/telemetry"))
        .await
        .expect("connect telemetry");
    let (mut control_ws, _) = connect_async(format!("ws://{addr}/ws/control"))
        .await
        .expect("connect control");

    // Send takeoff, then pitch forward.
    control_ws
        .send(Message::Text(
            r#"{"type":"command","action":"takeoff"}"#.into(),
        ))
        .await
        .expect("send takeoff");
    control_ws
        .send(Message::Text(
            r#"{"type":"axes","roll":0.0,"pitch":0.8,"throttle":0.0,"yaw":0.5}"#.into(),
        ))
        .await
        .expect("send axes");

    let control_sent = Instant::now();
    let mut saw_updated_state = false;
    while control_sent.elapsed() < Duration::from_millis(500) {
        if let Ok(Some(Ok(Message::Text(txt)))) =
            tokio::time::timeout(Duration::from_millis(100), telemetry_ws.next()).await
        {
            let payload: TelemetryPayload =
                serde_json::from_str(&txt).expect("valid telemetry json");
            if payload.airborne && payload.axes.pitch() > 0.4 && payload.axes.yaw() > 0.4 {
                assert!(
                    control_sent.elapsed() <= Duration::from_millis(100),
                    "telemetry update took {:?}, expected <= 100 ms",
                    control_sent.elapsed()
                );
                saw_updated_state = true;
                break;
            }
        }
    }
    assert!(
        saw_updated_state,
        "never observed updated drone state on /ws/telemetry"
    );

    // 4. Send E-Stop and verify axes zero within <= 40 ms (1 control tick).
    let estop_sent = Instant::now();
    control_ws
        .send(Message::Text(
            r#"{"type":"command","action":"estop"}"#.into(),
        ))
        .await
        .expect("send estop");

    let mut saw_estop = false;
    while estop_sent.elapsed() < Duration::from_millis(250) {
        if let Ok(Some(Ok(Message::Text(txt)))) =
            tokio::time::timeout(Duration::from_millis(80), telemetry_ws.next()).await
        {
            let payload: TelemetryPayload =
                serde_json::from_str(&txt).expect("valid telemetry json");
            if payload.emergency_stopped && payload.axes.is_neutral() && !payload.airborne {
                assert!(
                    estop_sent.elapsed() <= Duration::from_millis(40),
                    "E-Stop took {:?}, expected <= 40 ms",
                    estop_sent.elapsed()
                );
                saw_estop = true;
                break;
            }
        }
    }
    assert!(saw_estop, "never observed E-Stop on /ws/telemetry");

    handle.shutdown().await;
}

#[tokio::test]
async fn control_ws_disconnect_zeroes_axes_immediately() {
    let handle = spawn_server(ServerConfig::synthetic_for_test(320, 180, 30))
        .await
        .expect("spawn server");
    let addr = handle.addr;

    let (mut telemetry_ws, _) = connect_async(format!("ws://{addr}/ws/telemetry"))
        .await
        .expect("connect telemetry");
    let (mut control_ws, _) = connect_async(format!("ws://{addr}/ws/control"))
        .await
        .expect("connect control");

    control_ws
        .send(Message::Text(
            r#"{"type":"command","action":"takeoff"}"#.into(),
        ))
        .await
        .expect("send takeoff");
    control_ws
        .send(Message::Text(
            r#"{"type":"axes","roll":0.5,"pitch":0.8,"throttle":0.3,"yaw":0.9}"#.into(),
        ))
        .await
        .expect("send axes");

    // Wait until non-neutral axes are active.
    let deadline = Instant::now() + Duration::from_millis(500);
    while Instant::now() < deadline {
        if let Ok(Some(Ok(Message::Text(txt)))) =
            tokio::time::timeout(Duration::from_millis(100), telemetry_ws.next()).await
        {
            let payload: TelemetryPayload = serde_json::from_str(&txt).unwrap();
            if payload.airborne && !payload.axes.is_neutral() {
                break;
            }
        }
    }

    // Close /ws/control -> axes must fail safe to neutral immediately.
    control_ws.close(None).await.expect("close control ws");
    drop(control_ws);

    let mut saw_neutral = false;
    let neutral_deadline = Instant::now() + Duration::from_millis(400);
    while Instant::now() < neutral_deadline {
        if let Ok(Some(Ok(Message::Text(txt)))) =
            tokio::time::timeout(Duration::from_millis(100), telemetry_ws.next()).await
        {
            let payload: TelemetryPayload = serde_json::from_str(&txt).unwrap();
            if payload.axes.is_neutral() {
                saw_neutral = true;
                break;
            }
        }
    }
    assert!(
        saw_neutral,
        "axes must fail safe to neutral after /ws/control disconnects"
    );

    handle.shutdown().await;
}
