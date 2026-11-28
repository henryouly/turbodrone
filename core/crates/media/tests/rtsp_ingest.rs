//! Phase 2.3 integration test: pure-Rust `retina` RTSP/TCP H.265 ingest, `media-ffi` 720p decode,
//! `turbojpeg` JPEG output, and automatic recovery within < 5 s after killing and restarting the
//! mock RTSP server mid-stream.

use std::net::{IpAddr, Ipv4Addr, SocketAddr};
use std::process::Command;
use std::sync::Arc;
use std::time::{Duration, Instant};

use base64::Engine;
use drone_core::{PixelFormat, VideoSource};
use media::{HevcVideoSource, RtspIngestConfig};
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::net::{TcpListener, TcpStream};
use tokio::sync::watch;
use tokio::task::JoinHandle;

struct HevcFixture {
    vps: Vec<u8>,
    sps: Vec<u8>,
    pps: Vec<u8>,
    frames: Vec<Vec<Vec<u8>>>, // list of access units, each a list of NALUs (without start codes)
}

fn split_annexb_nalus(data: &[u8]) -> Vec<Vec<u8>> {
    let mut starts = Vec::new();
    let mut i = 0;
    while i + 3 < data.len() {
        if data[i] == 0 && data[i + 1] == 0 && data[i + 2] == 0 && data[i + 3] == 1 {
            starts.push((i, 4));
            i += 4;
        } else if data[i] == 0 && data[i + 1] == 0 && data[i + 2] == 1 {
            starts.push((i, 3));
            i += 3;
        } else {
            i += 1;
        }
    }
    let mut nalus = Vec::new();
    for (idx, &(pos, sc_len)) in starts.iter().enumerate() {
        let start = pos + sc_len;
        let end = starts
            .get(idx + 1)
            .map_or(data.len(), |&(next_pos, _)| next_pos);
        if start < end {
            nalus.push(data[start..end].to_vec());
        }
    }
    nalus
}

fn generate_720p_hevc_fixture() -> HevcFixture {
    let out = Command::new("ffmpeg")
        .args([
            "-nostdin",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=1280x720:rate=15:duration=1",
            "-frames:v",
            "15",
            "-c:v",
            "libx265",
            "-preset",
            "ultrafast",
            "-x265-params",
            "log-level=error:keyint=5:min-keyint=5:bframes=0:repeat-headers=1",
            "-f",
            "hevc",
            "pipe:1",
        ])
        .output()
        .expect("ffmpeg libx265 fixture generation");
    assert!(
        out.status.success(),
        "ffmpeg failed generating HEVC fixture"
    );

    let nalus = split_annexb_nalus(&out.stdout);
    let mut vps = Vec::new();
    let mut sps = Vec::new();
    let mut pps = Vec::new();
    let mut frames: Vec<Vec<Vec<u8>>> = Vec::new();
    let mut current: Vec<Vec<u8>> = Vec::new();

    for nalu in nalus {
        let nal_type = (nalu[0] >> 1) & 0x3F;
        match nal_type {
            32 => {
                if vps.is_empty() {
                    vps.clone_from(&nalu);
                }
                if !current.is_empty() {
                    frames.push(std::mem::take(&mut current));
                }
                current.push(nalu);
            }
            33 => {
                if sps.is_empty() {
                    sps.clone_from(&nalu);
                }
                current.push(nalu);
            }
            34 => {
                if pps.is_empty() {
                    pps.clone_from(&nalu);
                }
                current.push(nalu);
            }
            0..=31 => {
                current.push(nalu);
                frames.push(std::mem::take(&mut current));
            }
            _ => {}
        }
    }
    if !current.is_empty() {
        frames.push(current);
    }

    assert!(!vps.is_empty() && !sps.is_empty() && !pps.is_empty());
    assert_ne!(frames.len(), 0);
    HevcFixture {
        vps,
        sps,
        pps,
        frames,
    }
}

struct MockRtspServer {
    addr: SocketAddr,
    shutdown_tx: watch::Sender<bool>,
    task: JoinHandle<()>,
}

impl MockRtspServer {
    async fn start(bind_addr: SocketAddr, fixture: Arc<HevcFixture>) -> Self {
        let listener = TcpListener::bind(bind_addr).await.expect("bind mock RTSP");
        let addr = listener.local_addr().expect("local addr");
        let (shutdown_tx, mut shutdown_rx) = watch::channel(false);

        let task = tokio::spawn(async move {
            let mut clients = Vec::new();
            loop {
                tokio::select! {
                    changed = shutdown_rx.changed() => {
                        if changed.is_err() || *shutdown_rx.borrow() {
                            break;
                        }
                    }
                    accepted = listener.accept() => {
                        if let Ok((stream, _)) = accepted {
                            let fx = Arc::clone(&fixture);
                            let rx = shutdown_rx.clone();
                            clients.push(tokio::spawn(async move {
                                let _ = serve_rtsp_client(stream, fx, rx).await;
                            }));
                        }
                    }
                }
            }
            for c in clients {
                c.abort();
            }
        });

        Self {
            addr,
            shutdown_tx,
            task,
        }
    }

    async fn kill(self) {
        let _ = self.shutdown_tx.send(true);
        let _ = self.task.await;
    }
}

async fn write_rtp_interleaved(
    stream: &mut TcpStream,
    seq: &mut u16,
    timestamp: u32,
    marker: bool,
    payload: &[u8],
) -> std::io::Result<()> {
    let rtp_len = 12 + payload.len();
    let mut pkt = Vec::with_capacity(4 + rtp_len);
    pkt.push(b'$');
    pkt.push(0); // RTP channel 0
    pkt.extend_from_slice(&u16::try_from(rtp_len).unwrap().to_be_bytes());
    pkt.push(0x80); // V=2
    pkt.push(if marker { 0x80 | 0x60 } else { 0x60 });
    pkt.extend_from_slice(&seq.to_be_bytes());
    *seq = seq.wrapping_add(1);
    pkt.extend_from_slice(&timestamp.to_be_bytes());
    pkt.extend_from_slice(&0x1234_5678_u32.to_be_bytes()); // SSRC
    pkt.extend_from_slice(payload);
    stream.write_all(&pkt).await
}

async fn send_hevc_nalu_rtp(
    stream: &mut TcpStream,
    seq: &mut u16,
    timestamp: u32,
    is_last_nalu_in_au: bool,
    nalu: &[u8],
) -> std::io::Result<()> {
    const MAX_PAYLOAD: usize = 1200;
    if nalu.len() <= MAX_PAYLOAD {
        return write_rtp_interleaved(stream, seq, timestamp, is_last_nalu_in_au, nalu).await;
    }

    // RFC 7798 Fragmentation Unit (FU, type = 49)
    let nal_type = (nalu[0] >> 1) & 0x3F;
    let payload_hdr_0 = (nalu[0] & 0x81) | (49 << 1);
    let payload_hdr_1 = nalu[1];
    let body = &nalu[2..];
    let chunks: Vec<&[u8]> = body.chunks(MAX_PAYLOAD - 3).collect();

    for (i, chunk) in chunks.iter().enumerate() {
        let is_first = i == 0;
        let is_last = i + 1 == chunks.len();
        let mut fu = Vec::with_capacity(3 + chunk.len());
        fu.push(payload_hdr_0);
        fu.push(payload_hdr_1);
        let mut fu_header = nal_type;
        if is_first {
            fu_header |= 0x80;
        }
        if is_last {
            fu_header |= 0x40;
        }
        fu.push(fu_header);
        fu.extend_from_slice(chunk);
        write_rtp_interleaved(stream, seq, timestamp, is_last_nalu_in_au && is_last, &fu).await?;
    }
    Ok(())
}

#[allow(clippy::too_many_lines)]
async fn serve_rtsp_client(
    stream: TcpStream,
    fixture: Arc<HevcFixture>,
    mut shutdown: watch::Receiver<bool>,
) -> std::io::Result<()> {
    let mut reader = BufReader::new(stream);
    let b64 = base64::engine::general_purpose::STANDARD;
    let sdp = format!(
        "v=0\r\n\
         o=- 0 0 IN IP4 127.0.0.1\r\n\
         s=MockX69\r\n\
         t=0 0\r\n\
         m=video 0 RTP/AVP 96\r\n\
         a=rtpmap:96 H265/90000\r\n\
         a=fmtp:96 sprop-vps={};sprop-sps={};sprop-pps={}\r\n\
         a=control:trackID=0\r\n",
        b64.encode(&fixture.vps),
        b64.encode(&fixture.sps),
        b64.encode(&fixture.pps),
    );

    loop {
        let mut request_line = String::new();
        let n = tokio::select! {
            changed = shutdown.changed() => {
                if changed.is_err() || *shutdown.borrow() {
                    return Ok(());
                }
                continue;
            }
            res = reader.read_line(&mut request_line) => res?,
        };
        if n == 0 {
            return Ok(());
        }

        let method = request_line.split_whitespace().next().unwrap_or("");
        let mut cseq = String::from("1");
        loop {
            let mut header = String::new();
            let hlen = reader.read_line(&mut header).await?;
            if hlen == 0 || header == "\r\n" || header == "\n" {
                break;
            }
            if let Some((k, v)) = header.split_once(':')
                && k.trim().eq_ignore_ascii_case("CSeq")
            {
                cseq = v.trim().to_string();
            }
        }

        let stream_ref = reader.get_mut();
        match method {
            "OPTIONS" => {
                let resp = format!(
                    "RTSP/1.0 200 OK\r\nCSeq: {cseq}\r\nPublic: OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN\r\n\r\n"
                );
                stream_ref.write_all(resp.as_bytes()).await?;
            }
            "DESCRIBE" => {
                let resp = format!(
                    "RTSP/1.0 200 OK\r\nCSeq: {cseq}\r\nContent-Type: application/sdp\r\nContent-Length: {}\r\n\r\n{sdp}",
                    sdp.len()
                );
                stream_ref.write_all(resp.as_bytes()).await?;
            }
            "SETUP" => {
                let resp = format!(
                    "RTSP/1.0 200 OK\r\nCSeq: {cseq}\r\nTransport: RTP/AVP/TCP;unicast;interleaved=0-1\r\nSession: 12345678\r\n\r\n"
                );
                stream_ref.write_all(resp.as_bytes()).await?;
            }
            "PLAY" => {
                let resp = format!(
                    "RTSP/1.0 200 OK\r\nCSeq: {cseq}\r\nSession: 12345678\r\nRTP-Info: url=trackID=0;seq=1;rtptime=0\r\n\r\n"
                );
                stream_ref.write_all(resp.as_bytes()).await?;

                let mut seq = 1_u16;
                let mut ts = 0_u32;
                let mut interval = tokio::time::interval(Duration::from_millis(33));
                let mut frame_idx = 0_usize;
                loop {
                    tokio::select! {
                        changed = shutdown.changed() => {
                            if changed.is_err() || *shutdown.borrow() {
                                return Ok(());
                            }
                        }
                        _ = interval.tick() => {
                            let au = &fixture.frames[frame_idx % fixture.frames.len()];
                            frame_idx = frame_idx.wrapping_add(1);
                            for (i, nalu) in au.iter().enumerate() {
                                send_hevc_nalu_rtp(
                                    stream_ref,
                                    &mut seq,
                                    ts,
                                    i + 1 == au.len(),
                                    nalu,
                                )
                                .await?;
                            }
                            ts = ts.wrapping_add(3000);
                        }
                    }
                }
            }
            "TEARDOWN" => {
                let resp = format!("RTSP/1.0 200 OK\r\nCSeq: {cseq}\r\nSession: 12345678\r\n\r\n");
                stream_ref.write_all(resp.as_bytes()).await?;
                return Ok(());
            }
            _ => {
                let resp = format!("RTSP/1.0 501 Not Implemented\r\nCSeq: {cseq}\r\n\r\n");
                stream_ref.write_all(resp.as_bytes()).await?;
            }
        }
    }
}

#[tokio::test]
async fn rtsp_hevc_ingest_decodes_720p_jpeg_and_recovers_after_server_restart() {
    let fixture = Arc::new(generate_720p_hevc_fixture());
    let server1 = MockRtspServer::start(
        SocketAddr::new(IpAddr::V4(Ipv4Addr::LOCALHOST), 0),
        Arc::clone(&fixture),
    )
    .await;
    let rtsp_addr = server1.addr;
    let url = format!("rtsp://{rtsp_addr}/live/ch00_1");

    let mut config = RtspIngestConfig::new(url);
    config.read_timeout = Duration::from_secs(2);
    config.reconnect_delay = Duration::from_millis(200);

    let mut source = HevcVideoSource::new(config, true);
    source.start().await.expect("start HevcVideoSource");

    // Subscribe to raw HEVC broadcast to verify IDR-synced packets.
    let mut raw_rx = source
        .subscribe_raw_hevc()
        .expect("raw HEVC broadcast available");

    let first_raw = tokio::time::timeout(Duration::from_secs(5), raw_rx.recv())
        .await
        .expect("timed out waiting for raw HEVC packet")
        .expect("raw broadcast recv");
    assert!(
        first_raw.is_idr,
        "first broadcast HEVC packet must be an IDR"
    );

    // Pull decoded RGB24 frame and verify 1280x720 + valid turbojpeg JPEG output.
    let frame1 = tokio::time::timeout(Duration::from_secs(5), source.next_frame())
        .await
        .expect("timed out waiting for decoded frame 1")
        .expect("decode frame 1");
    assert_eq!(frame1.width, 1280);
    assert_eq!(frame1.height, 720);
    assert_eq!(frame1.format, PixelFormat::Rgb24);
    assert_eq!(frame1.data.len(), 1280 * 720 * 3);

    let img = turbojpeg::Image {
        pixels: frame1.data.as_ref(),
        width: 1280,
        pitch: 1280 * 3,
        height: 720,
        format: turbojpeg::PixelFormat::RGB,
    };
    let jpeg = turbojpeg::compress(img, 80, turbojpeg::Subsamp::Sub2x2).expect("jpeg compress");
    assert_eq!(&jpeg[0..2], &[0xFF, 0xD8], "valid JPEG SOI");
    assert_eq!(&jpeg[jpeg.len() - 2..], &[0xFF, 0xD9], "valid JPEG EOI");

    // Kill the mock RTSP server mid-stream, wait 300ms, restart on the same port,
    // and assert automatic recovery within < 5 s!
    server1.kill().await;
    tokio::time::sleep(Duration::from_millis(300)).await;

    let recovery_start = Instant::now();
    let server2 = MockRtspServer::start(rtsp_addr, Arc::clone(&fixture)).await;

    let mut recovered = None;
    while recovery_start.elapsed() < Duration::from_secs(5) {
        if let Ok(Ok(f)) = tokio::time::timeout(Duration::from_secs(2), source.next_frame()).await
            && f.frame_id > frame1.frame_id + 1
        {
            recovered = Some(f);
            break;
        }
    }
    let frame_after = recovered.expect("RTSP ingest did not recover within 5 s after restart");
    assert_eq!(frame_after.width, 1280);
    assert_eq!(frame_after.height, 720);
    assert!(
        recovery_start.elapsed() < Duration::from_secs(5),
        "recovery took {:?}",
        recovery_start.elapsed()
    );

    source.stop().await.expect("stop source");
    server2.kill().await;
}
