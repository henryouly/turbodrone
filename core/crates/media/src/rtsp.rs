//! Pure-Rust `retina` RTSP/TCP H.265 ingest broadcasting raw HEVC packets with automatic reconnect,
//! plus on-demand `media-ffi` decoding implementing [`drone_core::VideoSource`].

use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use async_trait::async_trait;
use bytes::Bytes;
use drone_core::{PixelFormat, VideoError, VideoFrame, VideoSource};
use futures_util::StreamExt;
use media_ffi::HevcDecoder;
use retina::client::{
    PlayOptions, Session, SessionGroup, SessionOptions, SetupOptions, TcpTransportOptions,
    Transport,
};
use retina::codec::{CodecItem, ParametersRef};
use tokio::sync::{broadcast, watch};
use tokio::task::JoinHandle;
use tracing::{info, warn};
use url::Url;

use crate::annexb::{hvcc_extradata_to_annexb, length_prefixed_to_annexb};

fn now_epoch_ms() -> i64 {
    let dur = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default();
    i64::try_from(dur.as_millis()).unwrap_or(i64::MAX)
}

/// Raw IDR-synchronized HEVC Annex-B packet broadcast by [`RtspHevcIngest`].
///
/// Shared between Phase 2 on-demand decoding (`HevcVideoSource`) and Phase 6 crash-safe
/// `.mdat`/`.meta` recording without re-encoding.
#[derive(Debug, Clone)]
pub struct HevcPacket {
    pub frame_id: u64,
    pub timestamp_ms: i64,
    pub pts_90khz: i64,
    pub is_idr: bool,
    pub width: u32,
    pub height: u32,
    /// Annex-B (`00 00 00 01`) access unit (with VPS/SPS/PPS prepended when `is_idr == true`).
    pub annexb_data: Bytes,
}

/// Configuration for [`RtspHevcIngest`].
#[derive(Debug, Clone)]
pub struct RtspIngestConfig {
    pub url: String,
    /// Stall timeout waiting for the next packet before reconnecting (default `3.0 s`).
    pub read_timeout: Duration,
    /// Delay between reconnect attempts after disconnect/error (default `500 ms`).
    pub reconnect_delay: Duration,
    /// Broadcast channel capacity (default `64` packets).
    pub broadcast_capacity: usize,
}

impl RtspIngestConfig {
    pub fn new(url: impl Into<String>) -> Self {
        Self {
            url: url.into(),
            read_timeout: Duration::from_secs(3),
            reconnect_delay: Duration::from_millis(500),
            broadcast_capacity: 64,
        }
    }
}

/// Background pure-Rust `retina` RTSP/TCP H.265 ingest task with auto-reconnect.
pub struct RtspHevcIngest {
    tx: broadcast::Sender<HevcPacket>,
    connected: Arc<AtomicBool>,
    shutdown_tx: watch::Sender<bool>,
    task: Option<JoinHandle<()>>,
}

impl RtspHevcIngest {
    /// Starts the RTSP/TCP H.265 ingest task.
    pub fn start(config: RtspIngestConfig) -> Self {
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

    /// Subscribes to the raw IDR-synced HEVC packet broadcast.
    pub fn subscribe(&self) -> broadcast::Receiver<HevcPacket> {
        self.tx.subscribe()
    }

    /// Returns `true` while an active RTSP/TCP session is streaming frames.
    pub fn is_connected(&self) -> bool {
        self.connected.load(Ordering::SeqCst)
    }

    /// Stops the ingest task and tears down any active RTSP session.
    pub async fn stop(&mut self) {
        let _ = self.shutdown_tx.send(true);
        if let Some(task) = self.task.take() {
            let _ = task.await;
        }
    }
}

impl Drop for RtspHevcIngest {
    fn drop(&mut self) {
        let _ = self.shutdown_tx.send(true);
    }
}

async fn run_ingest_loop(
    config: RtspIngestConfig,
    tx: broadcast::Sender<HevcPacket>,
    connected: Arc<AtomicBool>,
    mut shutdown: watch::Receiver<bool>,
) {
    let mut frame_id = 0_u64;

    loop {
        if *shutdown.borrow() {
            break;
        }

        match stream_once(&config, &tx, &connected, &mut frame_id, &mut shutdown).await {
            Ok(()) => break, // clean shutdown
            Err(err) => {
                connected.store(false, Ordering::SeqCst);
                warn!("RTSP ingest error ({}): {err}; reconnecting...", config.url);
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

fn extract_video_params(
    params: Option<&ParametersRef<'_>>,
    width: &mut u32,
    height: &mut u32,
    annexb_params: &mut Vec<u8>,
) {
    if let Some(ParametersRef::Video(vp)) = params {
        let (w, h) = vp.pixel_dimensions();
        if w > 0 && h > 0 {
            *width = w;
            *height = h;
        }
        let updated = hvcc_extradata_to_annexb(vp.extra_data());
        if !updated.is_empty() {
            *annexb_params = updated;
        }
    }
}

async fn stream_once(
    config: &RtspIngestConfig,
    tx: &broadcast::Sender<HevcPacket>,
    connected: &AtomicBool,
    frame_id: &mut u64,
    shutdown: &mut watch::Receiver<bool>,
) -> Result<(), String> {
    let url = Url::parse(&config.url).map_err(|e| format!("invalid RTSP url: {e}"))?;
    let session_group = Arc::new(SessionGroup::default());

    let mut session = tokio::time::timeout(
        config.read_timeout,
        Session::describe(url, SessionOptions::default().session_group(session_group)),
    )
    .await
    .map_err(|_| "RTSP DESCRIBE timeout".to_string())?
    .map_err(|e| format!("RTSP DESCRIBE failed: {e}"))?;

    let video_stream_i = session
        .streams()
        .iter()
        .position(|s| {
            s.media() == "video"
                && (s.encoding_name().eq_ignore_ascii_case("h265")
                    || s.encoding_name().eq_ignore_ascii_case("hevc"))
        })
        .ok_or_else(|| "no H.265/HEVC video stream in SDP".to_string())?;

    let mut width = 0_u32;
    let mut height = 0_u32;
    let mut annexb_params = Vec::new();
    extract_video_params(
        session.streams()[video_stream_i].parameters().as_ref(),
        &mut width,
        &mut height,
        &mut annexb_params,
    );

    session
        .setup(
            video_stream_i,
            SetupOptions::default().transport(Transport::Tcp(TcpTransportOptions::default())),
        )
        .await
        .map_err(|e| format!("RTSP SETUP failed: {e}"))?;

    let mut demuxed = session
        .play(PlayOptions::default())
        .await
        .map_err(|e| format!("RTSP PLAY failed: {e}"))?
        .demuxed()
        .map_err(|e| format!("RTSP demux failed: {e}"))?;

    info!(
        "RTSP H.265 stream connected: {} ({width}x{height})",
        config.url
    );
    connected.store(true, Ordering::SeqCst);

    let mut synced_idr = false;

    loop {
        let item = tokio::select! {
            changed = shutdown.changed() => {
                if changed.is_err() || *shutdown.borrow() {
                    return Ok(());
                }
                continue;
            }
            res = tokio::time::timeout(config.read_timeout, demuxed.next()) => {
                match res {
                    Ok(Some(Ok(item))) => item,
                    Ok(Some(Err(e))) => return Err(format!("RTSP stream error: {e}")),
                    Ok(None) => return Err("RTSP stream EOF".to_string()),
                    Err(_) => return Err("RTSP read timeout (stall)".to_string()),
                }
            }
        };

        if let CodecItem::VideoFrame(vf) = item {
            if vf.has_new_parameters() {
                extract_video_params(
                    demuxed.streams()[vf.stream_id()].parameters().as_ref(),
                    &mut width,
                    &mut height,
                    &mut annexb_params,
                );
            }

            let is_idr = vf.is_random_access_point();
            if !synced_idr {
                if !is_idr {
                    continue;
                }
                synced_idr = true;
            }

            let annexb = length_prefixed_to_annexb(vf.data(), &annexb_params, is_idr);
            if annexb.is_empty() {
                continue;
            }

            *frame_id = frame_id.saturating_add(1);
            let _ = tx.send(HevcPacket {
                frame_id: *frame_id,
                timestamp_ms: now_epoch_ms(),
                pts_90khz: vf.timestamp().timestamp(),
                is_idr,
                width,
                height,
                annexb_data: Bytes::from(annexb),
            });
        }
    }
}

/// [`VideoSource`] pulling raw HEVC packets from [`RtspHevcIngest`] and decoding them on demand
/// via [`HevcDecoder`] (`media-ffi`) inside `tokio::task::spawn_blocking`.
pub struct HevcVideoSource {
    config: RtspIngestConfig,
    prefer_vaapi: bool,
    ingest: Option<RtspHevcIngest>,
    rx: Option<broadcast::Receiver<HevcPacket>>,
    decoder: std::sync::Mutex<Option<HevcDecoder>>,
    running: bool,
}

impl HevcVideoSource {
    /// Creates a new stopped RTSP H.265 video source.
    pub fn new(config: RtspIngestConfig, prefer_vaapi: bool) -> Self {
        Self {
            config,
            prefer_vaapi,
            ingest: None,
            rx: None,
            decoder: std::sync::Mutex::new(None),
            running: false,
        }
    }

    /// Returns a broadcast receiver for raw HEVC packets (used by Phase 6 `.mdat`/`.meta` recorder).
    pub fn subscribe_raw_hevc(&self) -> Option<broadcast::Receiver<HevcPacket>> {
        self.ingest.as_ref().map(RtspHevcIngest::subscribe)
    }
}

#[async_trait]
impl VideoSource for HevcVideoSource {
    async fn start(&mut self) -> Result<(), VideoError> {
        if self.running {
            return Ok(());
        }
        let decoder =
            HevcDecoder::new(self.prefer_vaapi).map_err(|e| VideoError::Codec(e.to_string()))?;
        info!(
            "initialized media-ffi HevcDecoder (vaapi={})",
            decoder.is_vaapi()
        );
        let ingest = RtspHevcIngest::start(self.config.clone());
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
                        return Err(VideoError::Disconnected("RTSP ingest closed".into()));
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
                    warn!("HEVC decode error on frame {}: {err}", pkt.frame_id);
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
