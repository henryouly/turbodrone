//! Pure-Rust Lewei (`lewei_cmd`) TCP `7060` H.264 ingest with 1 Hz heartbeat and automatic
//! reconnect, plus on-demand `media-ffi` H.264 decoding implementing [`drone_core::VideoSource`].

use std::net::{IpAddr, Ipv4Addr, SocketAddr};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use async_trait::async_trait;
use bytes::Bytes;
use drone_core::{PixelFormat, VideoError, VideoFrame, VideoSource};
use media_ffi::H264Decoder;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpStream;
use tokio::sync::{broadcast, watch};
use tokio::task::JoinHandle;
use tracing::{info, warn};

use crate::lewei_wire::{
    CMD_HEARTBEAT, CMD_RET_REPLAY_END, CMD_START_STREAM, CMD_STOP_STREAM, H264IdrSync,
    LEWEI_HEADER_LEN, MAX_LEWEI_BODY_LEN, build_lewei_command, extract_and_unmunge_frame,
    parse_lewei_header,
};

fn now_epoch_ms() -> i64 {
    let dur = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default();
    i64::try_from(dur.as_millis()).unwrap_or(i64::MAX)
}

/// Raw IDR-synchronized H.264 Annex-B packet broadcast by [`LeweiH264Ingest`].
#[derive(Debug, Clone)]
pub struct H264Packet {
    pub frame_id: u64,
    pub timestamp_ms: i64,
    pub is_idr: bool,
    /// Annex-B (`00 00 00 01`) access unit (with SPS/PPS prepended when `is_idr == true`).
    pub annexb_data: Bytes,
}

/// Configuration for [`LeweiH264Ingest`].
#[derive(Debug, Clone)]
pub struct LeweiIngestConfig {
    /// Lewei TCP video endpoint (default `192.168.0.1:7060`).
    pub video_addr: SocketAddr,
    /// Request high-definition stream (`arg1 = 1` vs `0`; default `true`).
    pub highdef: bool,
    /// Reverse Lewei firmware byte obfuscation (`stream_type = 1 / 129`; default `true`).
    pub deobfuscate: bool,
    /// Stall timeout waiting for the next packet before reconnecting (default `3.0 s`).
    pub read_timeout: Duration,
    /// Interval between TCP `lewei_cmd` heartbeat packets (default `1.0 s`).
    pub heartbeat_interval: Duration,
    /// Delay between reconnect attempts after disconnect/error (default `500 ms`).
    pub reconnect_delay: Duration,
    /// Broadcast channel capacity (default `64` packets).
    pub broadcast_capacity: usize,
}

impl LeweiIngestConfig {
    pub fn new(video_addr: SocketAddr) -> Self {
        Self {
            video_addr,
            highdef: true,
            deobfuscate: true,
            read_timeout: Duration::from_secs(3),
            heartbeat_interval: Duration::from_secs(1),
            reconnect_delay: Duration::from_millis(500),
            broadcast_capacity: 64,
        }
    }
}

impl Default for LeweiIngestConfig {
    fn default() -> Self {
        Self::new(SocketAddr::new(IpAddr::V4(Ipv4Addr::new(192, 168, 0, 1)), 7060))
    }
}

/// Background pure-Rust Lewei TCP `7060` H.264 ingest task with 1 Hz heartbeat and auto-reconnect.
pub struct LeweiH264Ingest {
    tx: broadcast::Sender<H264Packet>,
    connected: Arc<AtomicBool>,
    shutdown_tx: watch::Sender<bool>,
    task: Option<JoinHandle<()>>,
}

impl LeweiH264Ingest {
    /// Starts the Lewei TCP `7060` H.264 ingest task.
    pub fn start(config: LeweiIngestConfig) -> Self {
        let (tx, _) = broadcast::channel(config.broadcast_capacity.max(8));
        let connected = Arc::new(AtomicBool::new(false));
        let (shutdown_tx, shutdown_rx) = watch::channel(false);

        let task_tx = tx.clone();
        let task_connected = Arc::clone(&connected);
        let task = tokio::spawn(async move {
            run_ingest_loop(config, task_tx, task_connected, shutdown_rx).await;
        });

        Self {
            tx,
            connected,
            shutdown_tx,
            task: Some(task),
        }
    }

    /// Subscribes to the raw IDR-synced H.264 packet broadcast.
    pub fn subscribe(&self) -> broadcast::Receiver<H264Packet> {
        self.tx.subscribe()
    }

    /// Returns `true` while an active Lewei TCP session is streaming frames.
    pub fn is_connected(&self) -> bool {
        self.connected.load(Ordering::SeqCst)
    }

    /// Stops the ingest task and sends `CMD_STOP_STREAM` cleanly.
    pub async fn stop(&mut self) {
        let _ = self.shutdown_tx.send(true);
        if let Some(task) = self.task.take() {
            let _ = task.await;
        }
    }
}

impl Drop for LeweiH264Ingest {
    fn drop(&mut self) {
        let _ = self.shutdown_tx.send(true);
    }
}

async fn run_ingest_loop(
    config: LeweiIngestConfig,
    tx: broadcast::Sender<H264Packet>,
    connected: Arc<AtomicBool>,
    mut shutdown: watch::Receiver<bool>,
) {
    let mut frame_id = 0_u64;

    loop {
        if *shutdown.borrow() {
            break;
        }

        match stream_once(&config, &tx, &connected, &mut frame_id, &mut shutdown).await {
            Ok(()) => break,
            Err(err) => {
                connected.store(false, Ordering::SeqCst);
                warn!(
                    "Lewei TCP ingest error ({}): {err}; reconnecting...",
                    config.video_addr
                );
                tokio::select! {
                    changed = shutdown.changed() => {
                        if changed.is_err() || *shutdown.borrow() {
                            break;
                        }
                    }
                    () = tokio::time::sleep(config.reconnect_delay) => {}
                }
            }
        }
    }

    connected.store(false, Ordering::SeqCst);
}

async fn stream_once(
    config: &LeweiIngestConfig,
    tx: &broadcast::Sender<H264Packet>,
    connected: &AtomicBool,
    frame_id: &mut u64,
    shutdown: &mut watch::Receiver<bool>,
) -> Result<(), String> {
    let stream = tokio::time::timeout(config.read_timeout, TcpStream::connect(config.video_addr))
        .await
        .map_err(|_| "TCP connect timeout".to_string())?
        .map_err(|e| format!("TCP connect failed: {e}"))?;
    let _ = stream.set_nodelay(true);

    let (mut reader, mut writer) = stream.into_split();

    let start_cmd = build_lewei_command(CMD_START_STREAM, u32::from(config.highdef), 0);
    writer
        .write_all(&start_cmd)
        .await
        .map_err(|e| format!("send start_stream failed: {e}"))?;

    info!("Lewei TCP H.264 stream connected: {}", config.video_addr);
    connected.store(true, Ordering::SeqCst);

    let mut idr_sync = H264IdrSync::default();
    let hb_cmd = build_lewei_command(CMD_HEARTBEAT, 0, 0);
    let mut hb_interval = tokio::time::interval(config.heartbeat_interval.max(Duration::from_millis(100)));
    hb_interval.tick().await; // consume immediate first tick

    let mut hdr_buf = [0_u8; LEWEI_HEADER_LEN];
    let mut body_buf: Vec<u8> = Vec::with_capacity(64 * 1024);

    loop {
        tokio::select! {
            changed = shutdown.changed() => {
                if changed.is_err() || *shutdown.borrow() {
                    let stop_cmd = build_lewei_command(CMD_STOP_STREAM, 0, 0);
                    let _ = writer.write_all(&stop_cmd).await;
                    return Ok(());
                }
            }
            _ = hb_interval.tick() => {
                if let Err(err) = writer.write_all(&hb_cmd).await {
                    return Err(format!("send heartbeat failed: {err}"));
                }
            }
            res = tokio::time::timeout(config.read_timeout, reader.read_exact(&mut hdr_buf)) => {
                match res {
                    Ok(Ok(_)) => {}
                    Ok(Err(e)) => return Err(format!("read header failed: {e}")),
                    Err(_) => return Err("read header timeout (stall)".to_string()),
                }

                let hdr = parse_lewei_header(&hdr_buf)?;
                let body_len = usize::try_from(hdr.body_size)
                    .map_err(|_| "invalid body size".to_string())?;
                if body_len > MAX_LEWEI_BODY_LEN {
                    return Err(format!("body_size {body_len} exceeds max {MAX_LEWEI_BODY_LEN}"));
                }

                body_buf.resize(body_len, 0);
                if body_len > 0 {
                    tokio::time::timeout(config.read_timeout, reader.read_exact(&mut body_buf))
                        .await
                        .map_err(|_| "read body timeout (stall)".to_string())?
                        .map_err(|e| format!("read body failed: {e}"))?;
                }

                if hdr.cmd_type == CMD_HEARTBEAT {
                    continue;
                }
                if hdr.cmd_type == CMD_RET_REPLAY_END {
                    return Err("stream ended by device".to_string());
                }

                let frame_bytes = match extract_and_unmunge_frame(&hdr, &body_buf, config.deobfuscate) {
                    Ok(bytes) => bytes,
                    Err(err) => {
                        warn!("skipping malformed Lewei video frame: {err}");
                        continue;
                    }
                };

                if let Some((is_idr, annexb)) = idr_sync.process_frame(&frame_bytes) {
                    *frame_id = frame_id.saturating_add(1);
                    let _ = tx.send(H264Packet {
                        frame_id: *frame_id,
                        timestamp_ms: now_epoch_ms(),
                        is_idr,
                        annexb_data: Bytes::from(annexb),
                    });
                }
            }
        }
    }
}

/// [`VideoSource`] pulling raw H.264 packets from [`LeweiH264Ingest`] and decoding them on demand
/// via [`H264Decoder`] (`media-ffi`) inside `tokio::task::spawn_blocking`.
pub struct LeweiH264VideoSource {
    config: LeweiIngestConfig,
    prefer_vaapi: bool,
    ingest: Option<LeweiH264Ingest>,
    rx: Option<broadcast::Receiver<H264Packet>>,
    decoder: std::sync::Mutex<Option<H264Decoder>>,
    running: bool,
}

impl LeweiH264VideoSource {
    /// Creates a new stopped Lewei TCP H.264 video source.
    pub fn new(config: LeweiIngestConfig, prefer_vaapi: bool) -> Self {
        Self {
            config,
            prefer_vaapi,
            ingest: None,
            rx: None,
            decoder: std::sync::Mutex::new(None),
            running: false,
        }
    }

    /// Returns a broadcast receiver for raw H.264 packets.
    pub fn subscribe_raw_h264(&self) -> Option<broadcast::Receiver<H264Packet>> {
        self.ingest.as_ref().map(LeweiH264Ingest::subscribe)
    }
}

#[async_trait]
impl VideoSource for LeweiH264VideoSource {
    async fn start(&mut self) -> Result<(), VideoError> {
        if self.running {
            return Ok(());
        }
        let decoder =
            H264Decoder::new(self.prefer_vaapi).map_err(|e| VideoError::Codec(e.to_string()))?;
        info!(
            "initialized media-ffi H264Decoder (vaapi={})",
            decoder.is_vaapi()
        );
        let ingest = LeweiH264Ingest::start(self.config.clone());
        let rx = ingest.subscribe();
        *self.decoder.lock().expect("decoder mutex poisoned") = Some(decoder);
        self.ingest = Some(ingest);
        self.rx = Some(rx);
        self.running = true;
        Ok(())
    }

    async fn next_frame(&mut self) -> Result<VideoFrame, VideoError> {
        if !self.running {
            return Err(VideoError::NotStarted);
        }

        loop {
            let pkt = {
                let rx = self.rx.as_mut().ok_or(VideoError::NotStarted)?;
                match rx.recv().await {
                    Ok(pkt) => pkt,
                    Err(broadcast::error::RecvError::Lagged(_)) => continue,
                    Err(broadcast::error::RecvError::Closed) => {
                        self.running = false;
                        return Err(VideoError::Disconnected("Lewei TCP ingest closed".into()));
                    }
                }
            };

            let mut decoder = self
                .decoder
                .lock()
                .expect("decoder mutex poisoned")
                .take()
                .ok_or_else(|| VideoError::Codec("decoder missing".into()))?;
            let data = pkt.annexb_data.clone();

            let (decoder, decode_res) = tokio::task::spawn_blocking(move || {
                let res = decoder.decode_annexb(&data);
                (decoder, res)
            })
            .await
            .map_err(|e| VideoError::Codec(format!("decode task join error: {e}")))?;

            *self.decoder.lock().expect("decoder mutex poisoned") = Some(decoder);

            match decode_res {
                Ok(Some(rgb_frame)) => {
                    return Ok(VideoFrame {
                        frame_id: pkt.frame_id,
                        timestamp_ms: pkt.timestamp_ms,
                        width: rgb_frame.width,
                        height: rgb_frame.height,
                        format: PixelFormat::Rgb24,
                        data: Bytes::from(rgb_frame.rgb24),
                        is_keyframe: pkt.is_idr,
                    });
                }
                Ok(None) => {}
                Err(err) => {
                    warn!("H.264 decode error on frame {}: {err}", pkt.frame_id);
                }
            }
        }
    }

    async fn stop(&mut self) -> Result<(), VideoError> {
        self.running = false;
        self.rx = None;
        *self.decoder.lock().expect("decoder mutex poisoned") = None;
        if let Some(mut ingest) = self.ingest.take() {
            ingest.stop().await;
        }
        Ok(())
    }

    fn is_running(&self) -> bool {
        self.running
    }
}
