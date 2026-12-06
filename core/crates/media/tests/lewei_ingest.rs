//! Integration test: pure-Rust Lewei TCP `7060` (`lewei_cmd`) H.264 ingest, `media-ffi`
//! 720p H.264 decode, `turbojpeg` JPEG output, and automatic recovery within < 5 s after
//! killing and restarting the mock Lewei TCP server mid-stream.

use std::net::{IpAddr, Ipv4Addr, SocketAddr};
use std::process::Command;
use std::sync::Arc;
use std::time::{Duration, Instant};

use drone_core::{PixelFormat, VideoSource};
use media::lewei_wire::{
    CMD_RET_STREAM, CMD_START_STREAM, LEWEI_FRAME_HEADER_LEN, LEWEI_HEADER_LEN, STREAM_TYPE_ONE,
    build_lewei_command, lewei_type_one_index, parse_lewei_header,
};
use media::{LeweiH264VideoSource, LeweiIngestConfig};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;
use tokio::sync::watch;
use tokio::task::JoinHandle;

fn generate_720p_h264_idr_frame() -> Vec<u8> {
    let out = Command::new("ffmpeg")
        .args([
            "-nostdin",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=1280x720:rate=15:duration=0.2",
            "-frames:v",
            "1",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-x264-params",
            "keyint=1:repeat-headers=1",
            "-f",
            "h264",
            "pipe:1",
        ])
        .output()
        .expect("ffmpeg libx264 fixture generation");
    assert!(
        out.status.success(),
        "ffmpeg failed generating H.264 fixture"
    );
    assert!(!out.stdout.is_empty(), "empty H.264 fixture");
    out.stdout
}

fn wrap_lewei_video_packet(h264_frame: &[u8], count: u64) -> Vec<u8> {
    let mut obfuscated = h264_frame.to_vec();
    let idx = lewei_type_one_index(count, u32::try_from(obfuscated.len()).unwrap());
    obfuscated[idx] = !obfuscated[idx];

    let body_len = LEWEI_FRAME_HEADER_LEN + obfuscated.len();
    let mut hdr = build_lewei_command(CMD_RET_STREAM, 0, u32::try_from(body_len).unwrap());
    hdr[26..30].copy_from_slice(&STREAM_TYPE_ONE.to_le_bytes());

    let mut frame_hdr = [0_u8; LEWEI_FRAME_HEADER_LEN];
    frame_hdr[4..8].copy_from_slice(&u32::try_from(obfuscated.len()).unwrap().to_le_bytes());
    frame_hdr[8..16].copy_from_slice(&count.to_le_bytes());

    let mut out = Vec::with_capacity(LEWEI_HEADER_LEN + body_len);
    out.extend_from_slice(&hdr);
    out.extend_from_slice(&frame_hdr);
    out.extend_from_slice(&obfuscated);
    out
}

async fn spawn_mock_lewei_server(
    bind_addr: SocketAddr,
    h264_frame: Arc<Vec<u8>>,
) -> (SocketAddr, watch::Sender<bool>, JoinHandle<()>) {
    let listener = TcpListener::bind(bind_addr).await.expect("bind mock lewei");
    let addr = listener.local_addr().expect("local addr");
    let (stop_tx, mut stop_rx) = watch::channel(false);

    let handle = tokio::spawn(async move {
        loop {
            let accept_res = tokio::select! {
                _ = stop_rx.changed() => break,
                res = listener.accept() => res,
            };
            let Ok((mut stream, _)) = accept_res else {
                break;
            };
            let frame = Arc::clone(&h264_frame);
            let mut conn_stop = stop_rx.clone();
            tokio::spawn(async move {
                let mut cmd_buf = [0_u8; LEWEI_HEADER_LEN];
                if stream.read_exact(&mut cmd_buf).await.is_err() {
                    return;
                }
                let Ok(hdr) = parse_lewei_header(&cmd_buf) else {
                    return;
                };
                if hdr.cmd_type != CMD_START_STREAM {
                    return;
                }

                let mut count = 1_u64;
                let mut tick = tokio::time::interval(Duration::from_millis(50));
                loop {
                    tokio::select! {
                        _ = conn_stop.changed() => break,
                        _ = tick.tick() => {
                            let pkt = wrap_lewei_video_packet(&frame, count);
                            if stream.write_all(&pkt).await.is_err() {
                                break;
                            }
                            count += 1;
                        }
                    }
                }
            });
        }
    });

    (addr, stop_tx, handle)
}

#[tokio::test]
async fn lewei_tcp_ingest_decodes_720p_h264_and_recovers_after_server_restart() {
    let fixture = Arc::new(generate_720p_h264_idr_frame());
    let (addr, stop_tx, server_handle) = spawn_mock_lewei_server(
        SocketAddr::new(IpAddr::V4(Ipv4Addr::LOCALHOST), 0),
        Arc::clone(&fixture),
    )
    .await;

    let mut cfg = LeweiIngestConfig::new(addr);
    cfg.read_timeout = Duration::from_secs(2);
    cfg.reconnect_delay = Duration::from_millis(200);

    let mut source = LeweiH264VideoSource::new(cfg, true);
    source.start().await.expect("start lewei video source");

    // 1. Decode initial 720p H.264 frame & verify valid TurboJPEG encoding.
    let frame1 = tokio::time::timeout(Duration::from_secs(5), source.next_frame())
        .await
        .expect("initial frame timeout")
        .expect("initial frame decode");
    assert_eq!(frame1.width, 1280);
    assert_eq!(frame1.height, 720);
    assert_eq!(frame1.format, PixelFormat::Rgb24);
    assert!(frame1.is_keyframe);

    let mut compressor = turbojpeg::Compressor::new().expect("turbojpeg");
    let jpeg = compressor
        .compress_to_vec(turbojpeg::Image {
            pixels: frame1.data.as_ref(),
            width: 1280,
            pitch: 1280 * 3,
            height: 720,
            format: turbojpeg::PixelFormat::RGB,
        })
        .expect("compress RGB24 to JPEG");
    assert!(jpeg.starts_with(&[0xFF, 0xD8]));

    // 2. Kill mock Lewei server mid-stream, then restart on the same port.
    let _ = stop_tx.send(true);
    let _ = server_handle.await;
    tokio::time::sleep(Duration::from_millis(150)).await;

    let recovery_start = Instant::now();
    let (_addr2, stop_tx2, server_handle2) = spawn_mock_lewei_server(addr, fixture).await;

    let frame2 = tokio::time::timeout(Duration::from_secs(5), source.next_frame())
        .await
        .expect("recovery frame timeout")
        .expect("recovery frame decode");
    assert_eq!(frame2.width, 1280);
    assert_eq!(frame2.height, 720);
    assert!(
        recovery_start.elapsed() < Duration::from_secs(5),
        "expected reconnect recovery < 5s"
    );

    source.stop().await.expect("stop video source");
    let _ = stop_tx2.send(true);
    let _ = server_handle2.await;
}
