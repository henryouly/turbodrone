//! Core HTTP & WebSocket hub (`/health`, `/api/metrics`, `/ws/video`, `/ws/telemetry`, `/ws/control`)
//! with deterministic `SafetyWatchdog` supervision across both `drone-sim` and `drone-x69`.

use std::collections::{HashMap, VecDeque};
use std::net::SocketAddr;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use axum::extract::State;
use axum::extract::ws::{Message, WebSocket, WebSocketUpgrade};
use axum::response::IntoResponse;
use axum::routing::get;
use axum::{Json, Router};
use bytes::{BufMut, Bytes, BytesMut};
use drone_core::{
    CameraTiltState, ControlFlags, FlightCommand, FlightTransport, PixelFormat, SafetyAction,
    SafetyConfig, SafetyWatchdog, SpeedTier, StickAxes, VideoFrame, VideoSource, WatchdogWarning,
};
use drone_sim::{
    Mp4VideoConfig, Mp4VideoSource, SimPhysicsConfig, SimulatorTransport, SyntheticVideoSource,
    WebcamVideoConfig, WebcamVideoSource,
};
use drone_x69::{X69LgTransport, X69TransportConfig, X69WireFormat};
use futures_util::{SinkExt, StreamExt};
use media::{
    HevcVideoSource, LeweiH264VideoSource, LeweiIngestConfig, RtspIngestConfig,
};
use serde::{Deserialize, Serialize};
use tokio::net::TcpListener;
use tokio::sync::{Notify, broadcast, watch};
use tokio::task::JoinHandle;
use tokio::time::MissedTickBehavior;
use tower_http::cors::{Any, CorsLayer};
use tower_http::services::ServeDir;
use tracing::{info, warn};

const VIDEO_CLIENT_QUEUE_CAP: usize = 2;
const CONTROL_TICK_MS: u64 = 40; // 25 Hz

fn now_epoch_ms() -> i64 {
    let dur = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default();
    i64::try_from(dur.as_millis()).unwrap_or(i64::MAX)
}

/// Video input mode for simulator runs.
#[derive(Debug, Clone)]
pub enum SimVideoMode {
    Mp4 {
        path: PathBuf,
        width: u32,
        height: u32,
        fps: u32,
    },
    Webcam {
        device: String,
        width: u32,
        height: u32,
        fps: u32,
    },
    Synthetic {
        width: u32,
        height: u32,
        fps: u32,
    },
}

/// Active drone backend (`sim`, physical/emulated `x69_lg`, or Lewei `x69_lewei`).
#[derive(Debug, Clone)]
pub enum DroneBackendConfig {
    Sim {
        video_mode: SimVideoMode,
    },
    X69Lg {
        control_addr: SocketAddr,
        rtsp_url: String,
        prefer_vaapi: bool,
        wire_format: X69WireFormat,
    },
    X69Lewei {
        control_addr: SocketAddr,
        video_addr: SocketAddr,
        deobfuscate: bool,
        prefer_vaapi: bool,
    },
}

/// Server runtime configuration.
#[derive(Debug, Clone)]
pub struct ServerConfig {
    pub bind_addr: SocketAddr,
    pub backend: DroneBackendConfig,
    pub jpeg_quality: i32,
    pub static_dir: Option<PathBuf>,
    pub safety: SafetyConfig,
}

impl ServerConfig {
    /// Lightweight synthetic simulator configuration bound to an ephemeral loopback port.
    pub fn synthetic_for_test(width: u32, height: u32, fps: u32) -> Self {
        Self {
            bind_addr: SocketAddr::from(([127, 0, 0, 1], 0)),
            backend: DroneBackendConfig::Sim {
                video_mode: SimVideoMode::Synthetic { width, height, fps },
            },
            jpeg_quality: 75,
            static_dir: None,
            safety: SafetyConfig::default(),
        }
    }
}

/// Simulated or estimated 3D pose included in telemetry broadcasts.
#[derive(Debug, Clone, Copy, Default, PartialEq, Serialize, Deserialize)]
pub struct PosePayload {
    pub x: f32,
    pub y: f32,
    pub z: f32,
    pub yaw_deg: f32,
}

/// Telemetry JSON payload streamed on `/ws/telemetry`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct TelemetryPayload {
    pub frame_id: u64,
    pub timestamp_ms: i64,
    pub drone_type: String,
    pub connected: bool,
    pub airborne: bool,
    pub emergency_stopped: bool,
    pub pose: PosePayload,
    pub camera_tilt: CameraTiltState,
    pub camera_tilt_deg: f32,
    pub speed_tier: SpeedTier,
    pub axes: StickAxes,
    pub fps_video: f32,
    pub encode_ms: f32,
    pub tick_count: u64,
    pub video_clients: usize,
    pub flight_timer_s: f32,
    pub warnings: Vec<WatchdogWarning>,
}

/// Health JSON payload returned by `GET /health`.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HealthPayload {
    pub status: String,
    pub drone_type: String,
    pub connected: bool,
    pub video_running: bool,
    pub frame_id: u64,
    pub fps_video: f32,
    pub encode_ms: f32,
    pub tick_count: u64,
    pub video_clients: usize,
    pub warnings: Vec<WatchdogWarning>,
}

/// Control messages accepted over `/ws/control`.
#[derive(Debug, Clone, Copy, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum ControlMessage {
    Axes {
        #[serde(default)]
        roll: f32,
        #[serde(default)]
        pitch: f32,
        #[serde(default)]
        throttle: f32,
        #[serde(default)]
        yaw: f32,
    },
    Command {
        action: ControlAction,
        #[serde(default)]
        value: Option<u8>,
    },
}

/// Discrete control actions accepted on `/ws/control`.
#[derive(Debug, Clone, Copy, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ControlAction {
    Takeoff,
    Land,
    Estop,
    ResetEstop,
    SetTilt,
    SetSpeedTier,
}

/// Per-client bounded dropping queue (capacity = 2) so slow browsers never stall the producer.
struct DroppingVideoQueue {
    buf: Mutex<VecDeque<Bytes>>,
    notify: Notify,
    closed: AtomicBool,
}

impl DroppingVideoQueue {
    fn new() -> Self {
        Self {
            buf: Mutex::new(VecDeque::with_capacity(VIDEO_CLIENT_QUEUE_CAP)),
            notify: Notify::new(),
            closed: AtomicBool::new(false),
        }
    }

    fn push(&self, frame: Bytes) {
        let mut q = self.buf.lock().expect("video queue mutex poisoned");
        while q.len() >= VIDEO_CLIENT_QUEUE_CAP {
            q.pop_front();
        }
        q.push_back(frame);
        drop(q);
        self.notify.notify_one();
    }

    fn close(&self) {
        self.closed.store(true, Ordering::SeqCst);
        self.notify.notify_waiters();
    }

    async fn pop(&self) -> Option<Bytes> {
        loop {
            let notified = self.notify.notified();
            if let Some(frame) = self
                .buf
                .lock()
                .expect("video queue mutex poisoned")
                .pop_front()
            {
                return Some(frame);
            }
            if self.closed.load(Ordering::SeqCst) {
                return None;
            }
            notified.await;
        }
    }
}

/// Fan-out hub distributing encoded binary video frames to all connected `/ws/video` clients.
#[derive(Default)]
struct VideoHub {
    next_id: AtomicU64,
    clients: Mutex<HashMap<u64, Arc<DroppingVideoQueue>>>,
}

impl VideoHub {
    fn subscribe(&self) -> (u64, Arc<DroppingVideoQueue>) {
        let id = self.next_id.fetch_add(1, Ordering::Relaxed);
        let queue = Arc::new(DroppingVideoQueue::new());
        self.clients
            .lock()
            .expect("video hub mutex poisoned")
            .insert(id, Arc::clone(&queue));
        (id, queue)
    }

    fn unsubscribe(&self, id: u64) {
        if let Some(q) = self
            .clients
            .lock()
            .expect("video hub mutex poisoned")
            .remove(&id)
        {
            q.close();
        }
    }

    fn publish(&self, frame: &Bytes) {
        let queues: Vec<Arc<DroppingVideoQueue>> = self
            .clients
            .lock()
            .expect("video hub mutex poisoned")
            .values()
            .cloned()
            .collect();
        for q in queues {
            q.push(frame.clone());
        }
    }

    fn client_count(&self) -> usize {
        self.clients.lock().expect("video hub mutex poisoned").len()
    }

    fn close_all(&self) {
        let queues: Vec<Arc<DroppingVideoQueue>> = self
            .clients
            .lock()
            .expect("video hub mutex poisoned")
            .drain()
            .map(|(_, q)| q)
            .collect();
        for q in queues {
            q.close();
        }
    }
}

#[derive(Default)]
struct VideoMetrics {
    frame_id: u64,
    fps_video: f32,
    encode_ms: f32,
    running: bool,
}

#[derive(Default)]
struct HardwareShadowState {
    airborne: bool,
    emergency_stopped: bool,
    camera_tilt: CameraTiltState,
    speed_tier: SpeedTier,
    axes: StickAxes,
    tick_count: u64,
}

enum ActiveTransport {
    Sim(SimulatorTransport),
    X69Lg {
        transport: X69LgTransport,
        shadow: Mutex<HardwareShadowState>,
    },
}

impl ActiveTransport {
    fn drone_type(&self) -> &'static str {
        match self {
            Self::Sim(_) => "sim",
            Self::X69Lg { transport, .. } => transport.name(),
        }
    }

    fn is_connected(&self) -> bool {
        match self {
            Self::Sim(s) => s.is_connected(),
            Self::X69Lg { transport, .. } => transport.is_connected(),
        }
    }

    fn reset_estop(&self) {
        match self {
            Self::Sim(s) => s.reset_estop(),
            Self::X69Lg { shadow, .. } => {
                shadow
                    .lock()
                    .expect("shadow mutex poisoned")
                    .emergency_stopped = false;
            }
        }
    }

    async fn send_command(&self, cmd: &FlightCommand) {
        match self {
            Self::Sim(s) => {
                let _ = s.send_command(cmd).await;
            }
            Self::X69Lg { transport, shadow } => {
                let _ = transport.send_command(cmd).await;
                let mut st = shadow.lock().expect("shadow mutex poisoned");
                if cmd.flags.emergency_stop {
                    st.emergency_stopped = true;
                    st.airborne = false;
                    st.axes = StickAxes::NEUTRAL;
                } else if !st.emergency_stopped {
                    if cmd.flags.land {
                        st.airborne = false;
                        st.axes = StickAxes::NEUTRAL;
                    } else if cmd.flags.takeoff {
                        st.airborne = true;
                    }
                    st.camera_tilt = cmd.camera_tilt;
                    st.speed_tier = cmd.speed_tier;
                    st.axes = if st.airborne {
                        cmd.effective_axes()
                    } else {
                        StickAxes::NEUTRAL
                    };
                }
            }
        }
    }

    fn step(&self, dt_secs: f32) {
        match self {
            Self::Sim(s) => s.step(dt_secs),
            Self::X69Lg { shadow, .. } => {
                let mut st = shadow.lock().expect("shadow mutex poisoned");
                st.tick_count = st.tick_count.saturating_add(1);
            }
        }
    }

    fn is_airborne(&self) -> bool {
        match self {
            Self::Sim(s) => s.state().airborne,
            Self::X69Lg { shadow, .. } => shadow.lock().expect("shadow mutex poisoned").airborne,
        }
    }
}

struct AppState {
    transport: ActiveTransport,
    desired_cmd: Mutex<FlightCommand>,
    watchdog: Mutex<SafetyWatchdog>,
    video_hub: VideoHub,
    telemetry_tx: broadcast::Sender<String>,
    video_metrics: Mutex<VideoMetrics>,
    control_clients: AtomicUsize,
}

impl AppState {
    fn build_telemetry(&self) -> TelemetryPayload {
        let now = tokio::time::Instant::now();
        let safety = self
            .watchdog
            .lock()
            .expect("watchdog mutex poisoned")
            .evaluate(now);
        let vm = self
            .video_metrics
            .lock()
            .expect("video metrics mutex poisoned");

        match &self.transport {
            ActiveTransport::Sim(sim_t) => {
                let sim = sim_t.state();
                TelemetryPayload {
                    frame_id: vm.frame_id,
                    timestamp_ms: now_epoch_ms(),
                    drone_type: "sim".to_string(),
                    connected: sim.connected,
                    airborne: sim.airborne,
                    emergency_stopped: sim.emergency_stopped || safety.estop_locked,
                    pose: PosePayload {
                        x: sim.x,
                        y: sim.y,
                        z: sim.z,
                        yaw_deg: sim.yaw_deg,
                    },
                    camera_tilt: sim.camera_tilt_state,
                    camera_tilt_deg: sim.camera_tilt_deg,
                    speed_tier: sim.speed_tier,
                    axes: sim.axes,
                    fps_video: vm.fps_video,
                    encode_ms: vm.encode_ms,
                    tick_count: sim.tick_count,
                    video_clients: self.video_hub.client_count(),
                    flight_timer_s: safety.flight_timer_s,
                    warnings: safety.warnings,
                }
            }
            ActiveTransport::X69Lg { transport, shadow } => {
                let st = shadow.lock().expect("shadow mutex poisoned");
                TelemetryPayload {
                    frame_id: vm.frame_id,
                    timestamp_ms: now_epoch_ms(),
                    drone_type: transport.name().to_string(),
                    connected: transport.is_connected(),
                    airborne: st.airborne,
                    emergency_stopped: st.emergency_stopped || safety.estop_locked,
                    pose: PosePayload::default(),
                    camera_tilt: st.camera_tilt,
                    camera_tilt_deg: 0.0,
                    speed_tier: st.speed_tier,
                    axes: st.axes,
                    fps_video: vm.fps_video,
                    encode_ms: vm.encode_ms,
                    tick_count: st.tick_count,
                    video_clients: self.video_hub.client_count(),
                    flight_timer_s: safety.flight_timer_s,
                    warnings: safety.warnings,
                }
            }
        }
    }

    fn broadcast_telemetry(&self) {
        let payload = self.build_telemetry();
        if let Ok(json) = serde_json::to_string(&payload) {
            let _ = self.telemetry_tx.send(json);
        }
    }
}

fn encode_binary_video_frame(frame: &VideoFrame, quality: i32) -> Result<Bytes, String> {
    let jpeg_bytes: Vec<u8> = match frame.format {
        PixelFormat::Jpeg => frame.data.to_vec(),
        PixelFormat::Rgb24 => {
            let width = usize::try_from(frame.width).map_err(|e| e.to_string())?;
            let height = usize::try_from(frame.height).map_err(|e| e.to_string())?;
            let image = turbojpeg::Image {
                pixels: frame.data.as_ref(),
                width,
                pitch: width * 3,
                height,
                format: turbojpeg::PixelFormat::RGB,
            };
            turbojpeg::compress(image, quality, turbojpeg::Subsamp::Sub2x2)
                .map_err(|e| e.to_string())?
                .to_vec()
        }
        PixelFormat::Hevc => {
            return Err("raw HEVC frames must be decoded via media-ffi before JPEG encode".into());
        }
    };

    let mut out = BytesMut::with_capacity(8 + jpeg_bytes.len());
    out.put_u64(frame.frame_id);
    out.put_slice(&jpeg_bytes);
    Ok(out.freeze())
}

async fn health_handler(State(state): State<Arc<AppState>>) -> Json<HealthPayload> {
    let t = state.build_telemetry();
    let vm = state
        .video_metrics
        .lock()
        .expect("video metrics mutex poisoned");
    Json(HealthPayload {
        status: "ok".to_string(),
        drone_type: state.transport.drone_type().to_string(),
        connected: state.transport.is_connected(),
        video_running: vm.running,
        frame_id: vm.frame_id,
        fps_video: vm.fps_video,
        encode_ms: vm.encode_ms,
        tick_count: t.tick_count,
        video_clients: state.video_hub.client_count(),
        warnings: t.warnings,
    })
}

async fn metrics_handler(State(state): State<Arc<AppState>>) -> Json<TelemetryPayload> {
    Json(state.build_telemetry())
}

async fn ws_video_handler(
    ws: WebSocketUpgrade,
    State(state): State<Arc<AppState>>,
) -> impl IntoResponse {
    ws.on_upgrade(move |socket| handle_ws_video(socket, state))
}

async fn handle_ws_video(socket: WebSocket, state: Arc<AppState>) {
    let (client_id, queue) = state.video_hub.subscribe();
    let (mut sender, mut receiver) = socket.split();

    loop {
        tokio::select! {
            frame = queue.pop() => {
                let Some(frame) = frame else {
                    break;
                };
                if sender.send(Message::Binary(frame)).await.is_err() {
                    break;
                }
            }
            incoming = receiver.next() => {
                match incoming {
                    Some(Ok(Message::Close(_)) | Err(_)) | None => break,
                    Some(Ok(_)) => {}
                }
            }
        }
    }

    state.video_hub.unsubscribe(client_id);
}

async fn ws_telemetry_handler(
    ws: WebSocketUpgrade,
    State(state): State<Arc<AppState>>,
) -> impl IntoResponse {
    ws.on_upgrade(move |socket| handle_ws_telemetry(socket, state))
}

async fn handle_ws_telemetry(socket: WebSocket, state: Arc<AppState>) {
    let (mut sender, mut receiver) = socket.split();
    let mut rx = state.telemetry_tx.subscribe();

    if let Ok(initial) = serde_json::to_string(&state.build_telemetry())
        && sender.send(Message::Text(initial.into())).await.is_err()
    {
        return;
    }

    loop {
        tokio::select! {
            msg = rx.recv() => {
                match msg {
                    Ok(json) => {
                        if sender.send(Message::Text(json.into())).await.is_err() {
                            break;
                        }
                    }
                    Err(broadcast::error::RecvError::Lagged(_)) => {}
                    Err(broadcast::error::RecvError::Closed) => break,
                }
            }
            incoming = receiver.next() => {
                match incoming {
                    Some(Ok(Message::Close(_)) | Err(_)) | None => break,
                    Some(Ok(_)) => {}
                }
            }
        }
    }
}

async fn ws_control_handler(
    ws: WebSocketUpgrade,
    State(state): State<Arc<AppState>>,
) -> impl IntoResponse {
    ws.on_upgrade(move |socket| handle_ws_control(socket, state))
}

fn apply_control_message(
    state: &AppState,
    parsed: ControlMessage,
) -> (bool, Option<FlightCommand>) {
    let mut immediate_estop = false;
    let mut immediate_dispatch: Option<FlightCommand> = None;

    let mut desired = state
        .desired_cmd
        .lock()
        .expect("desired_cmd mutex poisoned");
    match parsed {
        ControlMessage::Axes {
            roll,
            pitch,
            throttle,
            yaw,
        } => {
            desired.axes = StickAxes::new(roll, pitch, throttle, yaw);
            immediate_dispatch = Some(*desired);
        }
        ControlMessage::Command { action, value } => match action {
            ControlAction::Takeoff => {
                desired.flags.takeoff = true;
                immediate_dispatch = Some(*desired);
                desired.flags.takeoff = false;
            }
            ControlAction::Land => {
                desired.flags.land = true;
                desired.axes = StickAxes::NEUTRAL;
                immediate_dispatch = Some(*desired);
                desired.flags.land = false;
            }
            ControlAction::Estop => {
                *desired = FlightCommand::emergency_stop();
                state
                    .watchdog
                    .lock()
                    .expect("watchdog mutex poisoned")
                    .trigger_estop();
                immediate_estop = true;
            }
            ControlAction::ResetEstop => {
                state
                    .watchdog
                    .lock()
                    .expect("watchdog mutex poisoned")
                    .reset_estop();
                state.transport.reset_estop();
                *desired = FlightCommand::neutral();
                immediate_dispatch = Some(*desired);
            }
            ControlAction::SetTilt => {
                let raw = i32::from(value.unwrap_or(0));
                desired.camera_tilt = CameraTiltState::from_raw_clamped(raw);
                immediate_dispatch = Some(*desired);
            }
            ControlAction::SetSpeedTier => {
                let raw = i32::from(value.unwrap_or(1));
                desired.speed_tier = SpeedTier::from_index_clamped(raw);
                immediate_dispatch = Some(*desired);
            }
        },
    }
    (immediate_estop, immediate_dispatch)
}

async fn handle_ws_control(mut socket: WebSocket, state: Arc<AppState>) {
    let new_count = state.control_clients.fetch_add(1, Ordering::SeqCst) + 1;
    state
        .watchdog
        .lock()
        .expect("watchdog mutex poisoned")
        .set_ws_client_count(new_count, tokio::time::Instant::now());

    while let Some(Ok(msg)) = socket.next().await {
        let text = match msg {
            Message::Text(t) => t,
            Message::Close(_) => break,
            _ => continue,
        };

        let Ok(parsed) = serde_json::from_str::<ControlMessage>(&text) else {
            warn!("ignoring malformed /ws/control message: {text}");
            continue;
        };

        let (immediate_estop, immediate_dispatch) = apply_control_message(&state, parsed);

        if immediate_estop {
            let estop_cmd = FlightCommand::emergency_stop();
            state.transport.send_command(&estop_cmd).await;
            state.transport.step(0.04);
            state.broadcast_telemetry();
        } else if let Some(cmd) = immediate_dispatch {
            let now = tokio::time::Instant::now();
            let (safe_cmd, _) = state
                .watchdog
                .lock()
                .expect("watchdog mutex poisoned")
                .apply(&cmd, now);
            state.transport.send_command(&safe_cmd).await;
            state
                .watchdog
                .lock()
                .expect("watchdog mutex poisoned")
                .set_airborne(state.transport.is_airborne(), now);
            state.broadcast_telemetry();
        }
    }

    let remaining = state.control_clients.fetch_sub(1, Ordering::SeqCst) - 1;
    let now = tokio::time::Instant::now();
    state
        .watchdog
        .lock()
        .expect("watchdog mutex poisoned")
        .set_ws_client_count(remaining, now);

    if remaining == 0 {
        let neutral_cmd = {
            let mut desired = state
                .desired_cmd
                .lock()
                .expect("desired_cmd mutex poisoned");
            desired.axes = StickAxes::NEUTRAL;
            desired.camera_tilt = CameraTiltState::Neutral;
            *desired
        };
        let (safe_cmd, _) = state
            .watchdog
            .lock()
            .expect("watchdog mutex poisoned")
            .apply(&neutral_cmd, now);
        state.transport.send_command(&safe_cmd).await;
        state.broadcast_telemetry();
    }
}

/// Handle to a running server instance (with clean shutdown support for tests and `SIGTERM`).
pub struct ServerHandle {
    pub addr: SocketAddr,
    shutdown_tx: watch::Sender<bool>,
    tasks: Vec<JoinHandle<()>>,
}

impl ServerHandle {
    /// Signals all server tasks to stop and waits for them to exit cleanly.
    pub async fn shutdown(mut self) {
        let _ = self.shutdown_tx.send(true);
        for task in self.tasks.drain(..) {
            let _ = task.await;
        }
    }
}

impl Drop for ServerHandle {
    fn drop(&mut self) {
        let _ = self.shutdown_tx.send(true);
    }
}

fn build_video_source(backend: &DroneBackendConfig) -> Box<dyn VideoSource> {
    match backend {
        DroneBackendConfig::Sim { video_mode } => match video_mode {
            SimVideoMode::Mp4 {
                path,
                width,
                height,
                fps,
            } => Box::new(Mp4VideoSource::new(Mp4VideoConfig {
                path: path.clone(),
                width: *width,
                height: *height,
                fps: *fps,
                loop_playback: true,
                realtime_pacing: true,
            })),
            SimVideoMode::Webcam {
                device,
                width,
                height,
                fps,
            } => Box::new(WebcamVideoSource::new(WebcamVideoConfig {
                device: device.clone(),
                width: *width,
                height: *height,
                fps: *fps,
            })),
            SimVideoMode::Synthetic { width, height, fps } => {
                Box::new(SyntheticVideoSource::new(*width, *height, *fps))
            }
        },
        DroneBackendConfig::X69Lg {
            rtsp_url,
            prefer_vaapi,
            ..
        } => Box::new(HevcVideoSource::new(
            RtspIngestConfig::new(rtsp_url.clone()),
            *prefer_vaapi,
        )),
        DroneBackendConfig::X69Lewei {
            video_addr,
            deobfuscate,
            prefer_vaapi,
            ..
        } => {
            let mut cfg = LeweiIngestConfig::new(*video_addr);
            cfg.deobfuscate = *deobfuscate;
            Box::new(LeweiH264VideoSource::new(cfg, *prefer_vaapi))
        }
    }
}

fn spawn_control_task(state: Arc<AppState>, mut shutdown: watch::Receiver<bool>) -> JoinHandle<()> {
    tokio::spawn(async move {
        let mut interval = tokio::time::interval(Duration::from_millis(CONTROL_TICK_MS));
        interval.set_missed_tick_behavior(MissedTickBehavior::Skip);
        loop {
            tokio::select! {
                changed = shutdown.changed() => {
                    if changed.is_err() || *shutdown.borrow() {
                        break;
                    }
                }
                _ = interval.tick() => {
                    let cmd = {
                        let mut desired = state
                            .desired_cmd
                            .lock()
                            .expect("desired_cmd mutex poisoned");
                        let snapshot = *desired;
                        desired.flags = ControlFlags::default();
                        snapshot
                    };
                    let now = tokio::time::Instant::now();
                    let (safe_cmd, safety) = state
                        .watchdog
                        .lock()
                        .expect("watchdog mutex poisoned")
                        .apply(&cmd, now);
                    state.transport.send_command(&safe_cmd).await;
                    state.transport.step(0.04);
                    if safety.action == SafetyAction::Land {
                        state
                            .watchdog
                            .lock()
                            .expect("watchdog mutex poisoned")
                            .set_airborne(false, now);
                    } else {
                        state
                            .watchdog
                            .lock()
                            .expect("watchdog mutex poisoned")
                            .set_airborne(state.transport.is_airborne(), now);
                    }
                    state.broadcast_telemetry();
                }
            }
        }
    })
}

fn spawn_video_task(
    state: Arc<AppState>,
    mut shutdown: watch::Receiver<bool>,
    backend: DroneBackendConfig,
    jpeg_quality: i32,
) -> JoinHandle<()> {
    tokio::spawn(async move {
        let mut source = build_video_source(&backend);
        if let Err(err) = source.start().await {
            warn!("failed to start video source: {err}");
            state.video_hub.close_all();
            return;
        }
        state
            .video_metrics
            .lock()
            .expect("video metrics mutex poisoned")
            .running = true;

        let mut window_start = Instant::now();
        let mut window_frames = 0_u32;

        loop {
            let next = tokio::select! {
                changed = shutdown.changed() => {
                    if changed.is_err() || *shutdown.borrow() {
                        break;
                    }
                    continue;
                }
                frame = source.next_frame() => frame,
            };

            let frame = match next {
                Ok(f) => f,
                Err(err) => {
                    warn!("video source stopped: {err}");
                    break;
                }
            };

            state
                .watchdog
                .lock()
                .expect("watchdog mutex poisoned")
                .record_video_frame(tokio::time::Instant::now());

            let frame_id = frame.frame_id;
            let enc_start = Instant::now();
            let encoded = tokio::task::spawn_blocking(move || {
                encode_binary_video_frame(&frame, jpeg_quality)
            })
            .await;
            let encode_ms = enc_start.elapsed().as_secs_f32() * 1000.0;

            match encoded {
                Ok(Ok(bytes)) => {
                    state.video_hub.publish(&bytes);
                    window_frames = window_frames.saturating_add(1);
                    let elapsed = window_start.elapsed().as_secs_f32();
                    let mut vm = state
                        .video_metrics
                        .lock()
                        .expect("video metrics mutex poisoned");
                    vm.frame_id = frame_id;
                    vm.encode_ms = encode_ms;
                    if elapsed >= 0.5 {
                        #[allow(clippy::cast_precision_loss)]
                        let fps = (window_frames as f32) / elapsed;
                        vm.fps_video = fps;
                        window_start = Instant::now();
                        window_frames = 0;
                    }
                }
                Ok(Err(err)) => warn!("JPEG encode error on frame {frame_id}: {err}"),
                Err(err) => warn!("JPEG encode task join error: {err}"),
            }
        }

        let _ = source.stop().await;
        state
            .video_metrics
            .lock()
            .expect("video metrics mutex poisoned")
            .running = false;
        state.video_hub.close_all();
    })
}

/// Spawns the `axum` HTTP/WebSocket server, 25 Hz control/watchdog loop, and video encoder task.
pub async fn spawn_server(config: ServerConfig) -> Result<ServerHandle, std::io::Error> {
    let listener = TcpListener::bind(config.bind_addr).await?;
    let addr = listener.local_addr()?;

    let transport = match &config.backend {
        DroneBackendConfig::Sim { .. } => {
            let mut sim = SimulatorTransport::new(SimPhysicsConfig::default());
            sim.connect()
                .await
                .map_err(|e| std::io::Error::other(e.to_string()))?;
            ActiveTransport::Sim(sim)
        }
        DroneBackendConfig::X69Lg {
            control_addr,
            wire_format,
            ..
        } => {
            let mut x69 = X69LgTransport::new(X69TransportConfig {
                target_addr: *control_addr,
                wire_format: *wire_format,
                ..X69TransportConfig::default()
            });
            x69.connect()
                .await
                .map_err(|e| std::io::Error::other(e.to_string()))?;
            ActiveTransport::X69Lg {
                transport: x69,
                shadow: Mutex::new(HardwareShadowState::default()),
            }
        }
        DroneBackendConfig::X69Lewei { control_addr, .. } => {
            let mut x69 = X69LgTransport::new(X69TransportConfig {
                target_addr: *control_addr,
                ..X69TransportConfig::lewei_default()
            });
            x69.connect()
                .await
                .map_err(|e| std::io::Error::other(e.to_string()))?;
            ActiveTransport::X69Lg {
                transport: x69,
                shadow: Mutex::new(HardwareShadowState::default()),
            }
        }
    };

    let (telemetry_tx, _) = broadcast::channel::<String>(32);
    let state = Arc::new(AppState {
        transport,
        desired_cmd: Mutex::new(FlightCommand::neutral()),
        watchdog: Mutex::new(SafetyWatchdog::new(config.safety)),
        video_hub: VideoHub::default(),
        telemetry_tx,
        video_metrics: Mutex::new(VideoMetrics::default()),
        control_clients: AtomicUsize::new(0),
    });

    let (shutdown_tx, shutdown_rx) = watch::channel(false);
    let control_task = spawn_control_task(Arc::clone(&state), shutdown_rx.clone());
    let video_task = spawn_video_task(
        Arc::clone(&state),
        shutdown_rx.clone(),
        config.backend,
        config.jpeg_quality,
    );

    let cors = CorsLayer::new()
        .allow_origin(Any)
        .allow_methods(Any)
        .allow_headers(Any);

    let mut router = Router::new()
        .route("/health", get(health_handler))
        .route("/api/metrics", get(metrics_handler))
        .route("/ws/video", get(ws_video_handler))
        .route("/ws/telemetry", get(ws_telemetry_handler))
        .route("/ws/control", get(ws_control_handler))
        .with_state(Arc::clone(&state))
        .layer(cors);

    if let Some(static_dir) = config.static_dir {
        router = router.fallback_service(ServeDir::new(static_dir));
    }

    info!("surveillance-drone server listening on http://{addr}");

    let mut http_shutdown = shutdown_rx;
    let http_task = tokio::spawn(async move {
        let server = axum::serve(listener, router).with_graceful_shutdown(async move {
            let _ = http_shutdown.changed().await;
        });
        if let Err(err) = server.await {
            warn!("HTTP server error: {err}");
        }
    });

    Ok(ServerHandle {
        addr,
        shutdown_tx,
        tasks: vec![http_task, control_task, video_task],
    })
}
