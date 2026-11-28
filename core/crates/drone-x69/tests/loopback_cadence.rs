//! Loopback UDP integration test verifying Phase 2.1 X69 TX cadence:
//! - 25 Hz +/- 1 Hz wrapped 28-byte RC control packets over 5 seconds
//! - 1 Hz +/- 0.1 Hz 8-byte D1 keepalives over 5 seconds
//! - Valid magic, little-endian length, XOR checksum, one-shot flag clearing, and tilt bits

use std::net::{IpAddr, Ipv4Addr, SocketAddr};
use std::time::{Duration, Instant};

use drone_core::{CameraTiltState, ControlFlags, FlightCommand, FlightTransport, StickAxes};
use drone_x69::{
    CONTROL_WRAPPER_MAGIC, D1_KEEPALIVE, END_MARKER, PAYLOAD_LEN, START_MARKER, X69LgTransport,
    X69TransportConfig, xor_checksum,
};
use tokio::net::UdpSocket;

#[tokio::test]
async fn x69_loopback_udp_maintains_25hz_rc_and_1hz_d1_keepalive_over_5s() {
    let rx = UdpSocket::bind(SocketAddr::new(IpAddr::V4(Ipv4Addr::LOCALHOST), 0))
        .await
        .expect("bind loopback rx");
    let rx_addr = rx.local_addr().expect("local addr");

    let mut tx = X69LgTransport::new(X69TransportConfig {
        target_addr: rx_addr,
        bind_addr: SocketAddr::new(IpAddr::V4(Ipv4Addr::LOCALHOST), 0),
        ..X69TransportConfig::default()
    });
    tx.connect().await.expect("connect x69 transport");

    // Send a one-shot takeoff + tilt-up command mid-window.
    tx.send_command(&FlightCommand {
        axes: StickAxes::new(0.0, 0.2, 0.0, 0.0),
        camera_tilt: CameraTiltState::Up,
        flags: ControlFlags {
            takeoff: true,
            ..ControlFlags::default()
        },
        ..FlightCommand::default()
    })
    .await
    .expect("send command");

    let mut rc_count = 0_u32;
    let mut d1_count = 0_u32;
    let mut takeoff_packets = 0_u32;
    let mut tilt_up_packets = 0_u32;
    let mut buf = [0_u8; 64];

    let duration = Duration::from_secs(5);
    let started = Instant::now();
    while started.elapsed() < duration {
        let remaining = duration.saturating_sub(started.elapsed());
        if let Ok(Ok((len, _))) = tokio::time::timeout(remaining, rx.recv_from(&mut buf)).await {
            let pkt = &buf[..len];
            if len == 8 && pkt == D1_KEEPALIVE {
                d1_count += 1;
            } else if len == 28 {
                assert_eq!(&pkt[0..4], &CONTROL_WRAPPER_MAGIC);
                assert_eq!(u32::from_le_bytes(pkt[4..8].try_into().unwrap()), 20);
                assert_eq!(pkt[8], START_MARKER);
                assert_eq!(pkt[9], PAYLOAD_LEN);
                assert_eq!(pkt[26], xor_checksum(&pkt[10..26]));
                assert_eq!(pkt[27], END_MARKER);
                if (pkt[14] & 0x01) != 0 {
                    takeoff_packets += 1;
                }
                if pkt[15] == 0x08 {
                    tilt_up_packets += 1;
                }
                rc_count += 1;
            } else {
                panic!("unexpected packet len={len}: {pkt:02x?}");
            }
        }
    }

    tx.disconnect().await.expect("disconnect");

    let elapsed_s = started.elapsed().as_secs_f64();
    let rc_hz = f64::from(rc_count) / elapsed_s;
    let d1_hz = f64::from(d1_count) / elapsed_s;

    assert!(
        (24.0..=26.0).contains(&rc_hz),
        "expected 25 Hz +/- 1 Hz RC cadence, got {rc_hz:.2} Hz ({rc_count} pkts in {elapsed_s:.2}s)"
    );
    assert!(
        (0.9..=1.1).contains(&d1_hz),
        "expected 1 Hz +/- 0.1 Hz D1 keepalive cadence, got {d1_hz:.2} Hz ({d1_count} pkts in {elapsed_s:.2}s)"
    );
    assert_eq!(
        takeoff_packets, 1,
        "one-shot takeoff flag must clear after exactly 1 packet"
    );
    assert!(
        tilt_up_packets >= 100,
        "momentary tilt_up bit should persist while held, got {tilt_up_packets}"
    );
}
