# Surveillance Drone Project — Tech Stack & Architecture

> **Related Documents:** [Goal](./GOAL.md) · [Roadmap](./ROADMAP.md) · [Simulation & Testing](./SIMULATION.md)

## 1. High-Level System Architecture

The system uses a **three-process split architecture**:
1. **Rust Flight & Core Backend** — Deterministic real-time drone control, RTSP video ingest, autonomous state machine (`Patrol`, `AvoidObstacle`, `Investigate`, `Follow`, `SearchLost`), monocular depth **Obstacle Shield**, PID controller, safety watchdogs, SQLite persistence, crash-safe `.mdat`/`.meta` recording, instant JPEG snapshots, external alerts, and WebSocket/REST API.
2. **Python ML Inference Service (gRPC)** — GPU/CPU vision pipeline (metric monocular CV depth estimation via **YOLO26n-depth**, **YOLO26n** person detection, ByteTrack tracking, SCRFD face detection, ArcFace recognition, ArUco pose) communicating with Rust over low-latency local gRPC.
3. **SolidJS Operator Console** — Reactive web dashboard for live video + synchronized person/face/depth overlays, `1×–4×` synced digital zoom/pan, manual/gamepad takeover with `Precise`/`Normal`/`Aggressive` feel profiles, capability-driven controls (including ground-only gyro calibration), quick snapshot/manual recording, patrol configuration, live PID tuning, face enrollment, and incident playback.

```mermaid
flowchart LR
    subgraph Drone["Loiley X69 (172.16.11.1)"]
        RC["UDP :23458\n25Hz RC + 1Hz D1 Keepalive"]
        RTSP["RTSP :554\n/live/ch00_1 (720p HEVC/TCP)"]
    end

    subgraph Rust["Rust Backend — core/ (tokio + axum + tonic + sqlx)"]
        Ingest["Video Ingest\n(retina H.265 + media-ffi)"]
        FSM["Surveillance FSM +\nDepth Obstacle Shield +\nPID & Safety Watchdogs"]
        Flight["Flight Controller\n(25Hz UDP Task)"]
        Rec["Crash-Safe .mdat/.meta\nHEVC Recorder + Snapshots"]
        Alerts["Alert Dispatcher\n(Webhook / Telegram)"]
        DB[("SQLite\n(sqlx)")]
        WS["REST + WebSocket Hub\n(Binary JPEG + JSON Overlays)"]
    end

    subgraph Python["Python ML Orchestrator — server/ (gRPC over Linux UDS)"]
        Backend["ModelBackend\n(Dev: Local CPU | Prod: OVMS KServe REST-JPEG / gRPC)"]
        Track["5-Sector Depth Clearance +\nByteTrack + Face Align +\nIdentity FSM + ArUco"]
        Gallery[("Local Face Embeddings\n& Photos")]
    end

    subgraph OVMS["OpenVINO Model Server (Prod — KServe v2 REST :8000 / gRPC :9000)"]
        Models["OpenVINO IR Models\n(YOLO26n-depth · YOLO26n · SCRFD · ArcFace)"]
    end

    subgraph Frontend["SolidJS Operator Console — web/"]
        Canvas["Synced Video + SVG Overlay\n(1x-4x Digital Zoom/Pan + Depth Bar)"]
        Controls["Manual / Feel Profiles / Patrol /\nCalibrate / Quick Capture / E-Stop"]
        Tuning["Live PID, Depth & Zone Config"]
        Enroll["Known-People Enrollment\n& Incident Playback"]
    end

    RTSP --> Ingest
    Flight --> RC
    Ingest -- "gRPC AnalyzeFrame\n(JPEG + frame_id)" --> Backend
    Backend <.. "Prod: KServe v2 REST-JPEG / gRPC" ..> Models
    Backend --> Track
    Track <--> Gallery
    Track -- "Tracks + Identities +\n5-Sector Depth Clearance" --> FSM
    FSM --> Flight
    FSM --> Rec
    FSM --> Alerts
    FSM <--> DB
    Ingest -- "Binary JPEG (frame_id)" --> WS
    FSM -- "JSON Overlays + Depth + Telemetry" --> WS
    WS <--> Canvas
    WS <--> Controls
    WS <--> Tuning
    WS <--> Enroll
```

---

## 2. Rust Backend Stack (`core/`)

**Target Host & Repo:** Brand-new standalone repository (`core/`, `server/`, `web/`) running on **Linux (Ubuntu/Debian, no NVIDIA GPU)** — CPU inference in dev, **OpenVINO Model Server (OVMS)** in production.

### Core Runtime & Web/API
| Concern | Recommended Crate | Why |
| :--- | :--- | :--- |
| **Async Runtime** | `tokio` (multi-threaded) | Dedicated real-time intervals for 25 Hz RC TX, 1 Hz keepalive, watchdogs, and async WebSocket/gRPC I/O. |
| **HTTP / WebSocket Server** | `axum` + `tower-http` | Ergonomic REST endpoints (`/api/capabilities`, `/api/capture/photo`, `/api/people`, `/api/clips/...`), typed WebSocket handlers (`/ws/video`, `/ws/control`, `/ws/telemetry`), CORS, and static asset/clip serving. |
| **gRPC Client** | `tonic` + `prost` + `tonic-build` | Zero-copy protobuf codegen communicating with `server/` over a **Linux Unix Domain Socket** (`/tmp/surveillance-ml.sock`) for minimal local latency. |
| **Serialization & Config** | `serde`, `serde_json`, `toml` / `figment`, `dotenvy` | Strongly typed configs for drone protocol, depth obstacle shield thresholds, PID gains, patrol zones, and alert webhooks. |
| **Authentication (Phase 11)** | `argon2` + signed HTTP-only session cookie / bearer token | Optional single-operator login when exposing `web/` over LAN or Tailscale (disabled by default on localhost during dev). |
| **Logging & Diagnostics** | `tracing`, `tracing-subscriber`, `tracing-appender` | Structured JSON logs with rotation and per-task latency/jitter spans. |

### Video Ingest, Decoding & Recording (SentryShot-Style In-Process Rust)
| Concern | Recommended Approach | Why |
| :--- | :--- | :--- |
| **RTSP HEVC Ingest** | **`retina`** (`scottlamb/retina`, pure-Rust async RTSP/TCP with `h265` depacketizer) | Zero external `ffmpeg` CLI subprocess; waits for IDR keyframe, extracts VPS/SPS/PPS extradata, and fans out raw compressed HEVC packets via `tokio::sync::broadcast` to the recorder and on-demand decoder. |
| **On-Demand HEVC Decode & Scale** | Thin custom **`libavcodec` / `libswscale` FFI crate** (`core/crates/media-ffi`, modeled on SentryShot's `sentryshot_ffmpeg_h264`/`sentryshot_scale`) | Links only the minimal C decoder/scaler APIs (no monolithic `ffmpeg-next`), runs inside `spawn_blocking` with **Intel VA-API (`vaapi`)** hardware decode + software CPU fallback only for subscribers needing pixels. |
| **Fast JPEG Encode & Instant Snapshots** | `turbojpeg` (`libjpeg-turbo` bindings) | Encodes decoded 720p frames to JPEG in ~1–2 ms on CPU for `/ws/video`, gRPC `AnalyzeFrame`, and zero-reencode `POST /api/capture/photo` snapshots. |
| **Crash-Safe Rolling Recorder** | Compressed HEVC ring buffer (`5 s` IDR-aligned in RAM) → continuous **`<clip_id>.mdat` + `<clip_id>.meta`** files (triggered by `Follow` OR manual `REC` toggle) | Inspired by SentryShot's recording engine: zero encoding CPU during flight (unlike blocking MJPEG-AVI re-encoding), binary-searchable 25-byte sample index (`flags`, `pts`, `dts_offset`, `duration`, `offset`, `size`), and **100% crash-safe** on E-Stop or `SIGKILL`. |
| **On-The-Fly Playback Muxer** | Pure-Rust fMP4 (`moof`/`mdat`) muxer reading `.mdat`/`.meta` (+ optional `libavcodec` `h264_vaapi` / `libx264` transcode fallback) | Generates seekable MP4 fragments dynamically for HTTP `Range` playback; serves native HEVC fMP4 to HEVC-capable browsers or transcodes on-the-fly (`h264_vaapi` / `libx264 ultrafast`) when a browser lacks HEVC `<video>` support. |

### Drone Protocol, Control & Persistence
| Concern | Recommended Crate / Pattern | Why |
| :--- | :--- | :--- |
| **Drone UDP Transport** | `tokio::net::UdpSocket` behind a `FlightTransport` trait | Cleanly implements `X69LgTransport` (28-byte wrapped `ca 47 d5 00` packets @ 25 Hz + 1 Hz `D1` keepalive + ground-only `calibrate`) and `SimulatorTransport` (see [Simulation & Testing](./SIMULATION.md)). |
| **Patrol Engine, Depth Shield & PID** | Pure-Rust `patrol`, `obstacle`, `pid`, and `flight_feel` modules inside `drone-core` | Synchronous 25 Hz evaluation (`tokio::time::Instant`) with declarative `PatrolStep` primitives, deterministic `ObstacleShield` (`CAUTION`/`BLOCKED`/`AvoidObstacle` + depth-stale fail-safe), PID with derivative filter/anti-windup/slew-rate limiting, and manual-only `Precise`/`Normal`/`Aggressive` expo curves. |
| **Database** | `sqlx` with **SQLite** (WAL mode) | Single-file zero-ops persistence for known people metadata, patrol zones (`steps_json` + `waypoints_json` + avoidance thresholds), PID presets, incident logs, alert deliveries, and clip paths. |
| **External Alerts** | `reqwest` (with `rustls-tls`) | Async HTTP POST for generic JSON webhooks (Discord/Slack/Home Assistant) and Telegram Bot API (`sendPhoto` with incident snapshot). |

### Rust Workspace Layout
```text
core/
├── Cargo.toml                  # Workspace root
├── proto/
│   └── vision.proto            # Shared gRPC contract (Rust + Python)
└── crates/
    ├── drone-core/             # FlightTransport trait, RC/feel models, Patrol Engine, Depth ObstacleShield, PID, Watchdogs, FSM
    ├── drone-x69/              # Loiley X69 UDP RC transport + protocol parity tests + flag_probe
    ├── drone-sim/              # Webcam/MP4/2.5D outdoor-yard sim:scene (with Z-buffer depth GT) + wind/lag physics
    ├── vision-client/          # tonic gRPC client (UDS) + latest-frame drop slot
    ├── media-ffi/              # Minimal libavcodec/libswscale FFI (vaapi/sw decode + optional h264_vaapi/libx264)
    ├── media/                  # retina ingest fan-out, turbojpeg, .mdat/.meta recorder, fMP4 muxer + sidecar
    ├── storage/                # sqlx SQLite migrations & repositories
    └── server/                 # axum binary (REST, capabilities, snapshot/REC, Range fMP4 API, WS hub, alerts, Argon2 auth)
```

---

## 3. Python ML Service (`server/`) & OpenVINO Model Server (Prod)

`server/` exposes a single stable `vision.proto` gRPC contract to `core/` while abstracting neural-network execution behind a pluggable `ModelBackend` interface (`ML_BACKEND=local_cpu` in dev vs `ML_BACKEND=ovms` in prod):

| Concern | Dev (`ML_BACKEND=local_cpu`) | Prod (`ML_BACKEND=ovms`) | Why |
| :--- | :--- | :--- | :--- |
| **Inference Engine** | Local CPU (`ultralytics` CPU + `onnxruntime` CPU) | **[OpenVINO Model Server](https://github.com/openvinotoolkit/model_server)** (`openvino/model_server:2023.0-gpu` with `/dev/dri`) via **KServe v2 Binary JPEG REST (`:8000`)** or gRPC (`:9000`) | Zero-setup CPU workflow during dev; pinned to `2023.0-gpu` for Intel Gen9.5 UHD Graphics 600 compatibility; C++ OpenVINO IR v11 (`NHWC UINT8` fused `PrePostProcessor`, `FP16` weights, `FP32` output) in prod without changing `core/` or `web/`. |
| **gRPC Frontend** | `grpcio` over Linux UDS (`/tmp/surveillance-ml.sock`) | Same `server/` UDS gRPC service acting as stateful tracker/depth-clearance/gallery orchestrator calling OVMS | Keeps 5-sector depth EMA/masking, ByteTrack, face alignment, Known-People NumPy gallery, and ArUco outside OVMS while offloading all CNN/ViT forward passes to OVMS. |
| **Monocular Depth Estimation** | `ultralytics` / `onnxruntime` CPU **YOLO26n-depth** (`yolo26n-depth`, metric meters @ `384×384` default or `320×320` fast; Depth Anything V2 Small Apache-2.0 fallback) | Exported **OpenVINO IR v11** (`.xml`/`.bin`, `NHWC UINT8` BGR in → `FP32` `(1,1,H,W)` out, `FP16` weights) served by OVMS (`~4.9 FPS` @ `384×384`, `~6.7 FPS` @ `320×320` on Intel UHD 600 GPU via `kserve-rest-jpeg`) | ~5× faster than Depth Anything V2 Small on Intel CPU/iGPU and outputs direct metric meters; extracts sky/ground-masked, temporally EMA-smoothed 5-sector near-quantile clearance estimates and per-person distances. |
| **Person Detection** | `ultralytics` **YOLO26n** (`yolo26n`, `imgsz=320`/`416`, CPU ONNX) | Exported **OpenVINO IR v11** (`.xml`/`.bin`, `NHWC UINT8` BGR in → person-only `(1,5,2100)` `FP32` out, `FP16` weights) served by OVMS (`~20.7 FPS` on Intel UHD 600 GPU via `kserve-rest-jpeg`) | Fast `320×320` person detection (`class=0`) with strong small-target recall; avoids OVMS `2023.0` GPU `TopK` overhead while shrinking response payload `8.4×` (`41 KB`). |
| **Multi-Object Tracking** | `supervision` (`sv.ByteTrack`) | Same (in `server/`) | Lightweight Kalman-filter association keeping `track_id` stable across occlusions. |
| **Face Detection & Recognition** | `insightface` (`buffalo_sc` — **SCRFD** + **ArcFace**) on CPU `onnxruntime` | SCRFD & ArcFace exported to **OpenVINO IR** served by OVMS (5-point alignment + cosine match in `server/`) | Lightweight `buffalo_sc` (`w600k_mbf`) runs comfortably on CPU in dev and accelerates cleanly under OVMS in prod. |
| **ArUco Marker Detection (Phase 10.1)** | `opencv-contrib-python` (`cv2.aruco`) | Same (in `server/`) | Built-in pose estimation (`estimatePoseSingleMarkers` / `solvePnP`) for drift-free outdoor visual-anchor waypoint patrol. |
| **Vector Matching** | `numpy` (cosine similarity over L2-normalized embedding matrix) | Same (in `server/`) | For 1–500 known people, a single NumPy matrix multiply takes `< 0.1 ms` on CPU. |
| **Packaging** | `uv` + `pyproject.toml` | Same + OVMS model repository (`models/<name>/1/*.xml,*.bin`) | Fast, reproducible local dev and containerized OVMS prod deployment. |

### Shared gRPC Contract (`proto/vision.proto`)

```protobuf
syntax = "proto3";
package surveillance.vision.v1;

service VisionService {
  // Single-frame inference (Rust drops stale frames before sending so latency never queues up)
  rpc AnalyzeFrame (AnalyzeFrameRequest) returns (AnalyzeFrameResponse);
  // Face gallery management
  rpc EnrollPerson (EnrollPersonRequest) returns (EnrollPersonResponse);
  rpc DeletePerson (DeletePersonRequest) returns (DeletePersonResponse);
  rpc ReloadGallery (Empty) returns (GalleryStatus);
  rpc Health (Empty) returns (HealthResponse);
}

enum IdentityState {
  IDENTITY_UNKNOWN = 0;
  IDENTITY_PENDING = 1;
  IDENTITY_KNOWN = 2;
}

enum ObstacleAlert {
  OBSTACLE_CLEAR = 0;
  OBSTACLE_CAUTION = 1;
  OBSTACLE_BLOCKED = 2;
  OBSTACLE_UNKNOWN = 3; // Low confidence / washed out / depth disabled
}

message AnalyzeFrameRequest {
  uint64 frame_id = 1;
  int64 timestamp_ms = 2;
  bytes jpeg_data = 3;         // 720p JPEG (fast over localhost/UDS, ~40-80 KB)
  bool detect_aruco = 4;       // Enabled during ArUco waypoint patrol (Phase 10.1)
  bool estimate_depth = 5;     // Enabled for outdoor monocular depth obstacle avoidance
}

message TrackedPerson {
  uint32 track_id = 1;
  float x1 = 2;                // Normalized [0..1]
  float y1 = 3;
  float x2 = 4;
  float y2 = 5;
  float confidence = 6;
  IdentityState identity_state = 7;
  string person_id = 8;        // Empty unless KNOWN
  string person_name = 9;
  float match_score = 10;      // Cosine similarity [0..1]
  bool face_visible = 11;
}

message DepthSummary {
  // 5 horizontal forward-ROI clearance estimates in meters [left, center_left, center, center_right, right]
  repeated float sector_clearance_m = 1;
  float min_center_clearance_m = 2;
  float suggested_avoid_yaw = 3;   // Normalized [-1..1], negative = left, positive = right
  ObstacleAlert alert = 4;
  float confidence = 5;            // [0..1]; below threshold triggers depth-stale/low-conf fail-safe
  float depth_inference_ms = 6;
}

message AnalyzeFrameResponse {
  uint64 frame_id = 1;
  float inference_ms = 2;
  repeated TrackedPerson persons = 3;
  DepthSummary depth = 4;
}
```

> **Backpressure rule:** Rust uses a **latest-frame-only slot** (capacity 1, overwrite-on-new) feeding the gRPC worker. If inference takes 50 ms while video arrives at 30 FPS (33 ms), stale frames are dropped before gRPC—preventing unbounded latency buildup. On CPU dev (or constrained Intel iGPUs), `server/` can run YOLO26n + YOLO26n-depth in parallel or stride depth every 2nd–3rd frame while keeping depth freshness well under the `500 ms` Rust shield timeout.

---

## 4. SolidJS Frontend Stack (`web/`)

| Concern | Recommended Tool | Why |
| :--- | :--- | :--- |
| **Framework** | **SolidJS** + TypeScript + **Vite** | Fine-grained reactivity updates bounding-box overlays, 5-sector depth bars, telemetry gauges, and PID readouts at 30 Hz without React virtual-DOM diffing overhead. |
| **Routing & Data** | `@solidjs/router` + `@tanstack/solid-query` | Clean multi-view navigation (Live Console, Known People, Incidents, Settings) and cached REST calls. |
| **Styling & Components** | **Tailwind CSS v4** + **Kobalte** (accessible headless Solid primitives) + `lucide-solid` | Fast, dark-mode operator UI with accessible sliders, dialogs, capability-gated controls, and switches for PID/depth/zone configuration. |
| **Video Rendering & Digital Zoom/Pan** | HTML5 `<canvas>` + `createImageBitmap(blob)` inside a shared `1×–4×` CSS zoom/pan viewport wrapper | Accepts `[8-byte u64 frame_id][JPEG bytes]` over `/ws/video`, draws to canvas with zero DOM thrashing, pairs each painted `frame_id` with its overlay payload, and transforms `<canvas>` + `<svg>` together so operators can zoom in on distant outdoor subjects without misaligned boxes. |
| **Overlay Rendering** | Synchronized `<svg>` layer over `<canvas>` | Crisp, resolution-independent bounding boxes (green = `Known`, amber = `Pending`, red = `Unknown`), track IDs, **5-sector monocular depth clearance HUD bar** (green/amber/red + clearance meters), deadzone crosshair, and virtual tilt gauge. |
| **Quick Capture & Clip Playback** | Floating shutter (`POST /api/capture/photo`) & manual `REC` toggle + HTML5 `<video>` (on-the-fly fMP4 with HTTP `206` Range seeking + `h264_vaapi`/`libx264` fallback) + `<svg>` sidecar replay | Instant patrol evidence snapshots, manual recording straight into crash-safe `.mdat`/`.meta`, and scrubbable replay with frame-aligned `.events.jsonl` bounding boxes and FSM state markers. |
| **Manual Input & Flight Feel** | Keyboard (`WASD` + Arrows + `PageUp`/`PageDown` + `Space` E-Stop) + HTML5 Gamepad API + `Precise`/`Normal`/`Aggressive` manual feel selector | Replicates and improves on TurboDrone's [`useControls.ts`](../../references/frontend/src/hooks/useControls.ts), firing immediate backend-enforced manual takeover over `/ws/control`. |

---

## 5. Wire Protocols & Synchronization

### HTTP & WebSocket Endpoints (Rust ↔ SolidJS)
1. **`GET /api/capabilities`**: Returns backend control capabilities (`{ drone_type, takeoff, land, estop, camera_tilt, speed_control, calibrate, open_loop_patrol, depth_avoidance, aruco_patrol }`) so `web/` adapts cleanly across `drone-sim` and `drone-x69`.
2. **`POST /api/capture/photo` & `POST /api/recording/{start,stop}`**: Saves the latest already-encoded JPEG frame (zero re-encode) or toggles manual crash-safe `.mdat`/`.meta` recording.
3. **`/ws/video` (Binary, Server → Client)**:
   - Binary frame format: `[u64 big-endian frame_id (8 bytes)][raw JPEG bytes]`.
   - Server maintains a size-2 dropping channel per client so slow browsers never stall the flight loop.
4. **`/ws/telemetry` (JSON, Server → Client, ~20–30 Hz)**:
   - Carries `{ frame_id, fsm_state, active_target_track_id, persons: [...], depth: { sector_clearance_m, min_center_clearance_m, alert, confidence }, axes, flight_feel, camera_tilt, recording, flight_timer_s, fps_video, fps_ml, rtt_ms, warnings }`.
   - SolidJS matches `overlays.frame_id` against the latest rendered video `frame_id` (falling back to latest overlay if ML lags by 1–2 frames).
5. **`/ws/control` (JSON, Bidirectional)**:
   - Client sends stick axes (`30 Hz`), one-shot commands (`arm`, `takeoff`, `land`, `estop`, `reset_estop`, `calibrate`, `set_mode`, `select_target`, `set_patrol_zone`, `set_speed_tier`, `set_flight_feel`), and live PID / depth-shield parameter updates.

### SQLite Core Schema (`storage/migrations/`)
- `known_people (id TEXT PK, name TEXT, notes TEXT, created_at DATETIME)`
- `face_embeddings (id TEXT PK, person_id TEXT FK, image_path TEXT, embedding BLOB, created_at DATETIME)`
- `patrol_zones (id TEXT PK, name TEXT, mode TEXT, yaw_speed REAL, sweep_duration_s REAL, tilt_angles_json TEXT, steps_json TEXT, waypoints_json TEXT, avoidance_config_json TEXT, is_default BOOL)`
- `pid_profiles (id TEXT PK, name TEXT, yaw_kp REAL, yaw_ki REAL, yaw_kd REAL, pitch_kp REAL, pitch_ki REAL, pitch_kd REAL, target_box_width REAL, deadzone_x REAL, deadzone_y REAL, max_output REAL)`
- `incidents (id TEXT PK, started_at DATETIME, ended_at DATETIME, track_id INT, duration_s REAL, clip_id TEXT, snapshot_path TEXT, disposition TEXT, notes TEXT, created_at DATETIME)`
- `incident_events (id INTEGER PK, incident_id TEXT FK, kind TEXT, payload_json TEXT, created_at DATETIME)`
- `alert_channels (id TEXT PK, kind TEXT, config_json TEXT, triggers_json TEXT, enabled BOOL, cooldown_s INT)`
- `alert_deliveries (id INTEGER PK, incident_id TEXT FK, channel_id TEXT FK, status TEXT, error_msg TEXT, delivered_at DATETIME)`

---

## 6. Key Architecture Tradeoffs & Rationale

| Decision | Chosen Approach | Tradeoff Accepted |
| :--- | :--- | :--- |
| **Monocular CV Depth (YOLO26n-depth) + Rust Obstacle Shield** | Enables GPS-free / LiDAR-free outdoor obstacle avoidance with direct metric meters (~5× faster than Depth Anything V2 Small on Intel CPU/iGPU), deterministic braking/steering in Rust (`core/`), and OpenVINO IR acceleration via OVMS in prod (`384×384` default / `320×320` fast). | Monocular depth has resolution-dependent metric scale shift and blind spots (rear/side, thin wires/branches, severe glare); mitigated via per-resolution scalar calibration / visual anchors, near-quantile + EMA smoothing, conservative `BLOCKED` margins, forward-only yaw steering, and depth-stale hover fail-safe. |
| **Rust + Python gRPC split + OVMS prod backend** | Keeps flight safety deterministic in Rust (`core/`), enables fast zero-setup CPU dev in `server/`, and swaps to C++ OpenVINO Model Server (KServe v2 gRPC) in prod via `ML_BACKEND=ovms` with zero changes to `core/` or `web/`. | Adds one extra container/process (`ovms`) in production (supervised and health-checked in Phase 11). |
| **Declarative Rust `PatrolStep` Engine vs. Python Sleep Threads** | Steps `360° Sweep`, `Sector Sentry`, and depth-guarded `Circle`/`Square` perimeter legs synchronously inside the 25 Hz Rust loop with monotonic `tokio::time::Instant` and 1-tick preemption. | Requires expressing patrol sequences as typed steps rather than arbitrary Python scripts, trading scripting flexibility for hard real-time determinism and safety. |
| **SentryShot-style `retina` + `media-ffi` + `.mdat`/`.meta`** | Pure-Rust RTSP/TCP H.265 ingest, zero `ffmpeg` CLI subprocesses, zero recording CPU during flight (both auto-incident and manual `REC`), and crash-proof sample-indexed storage. | Requires maintaining a minimal `libavcodec`/`libswscale` FFI crate and on-the-fly fMP4 muxing (with `h264_vaapi`/`libx264` fallback for Linux browsers lacking HEVC playback). |
| **WebSocket Binary JPEG** | Simple, zero-codec-mismatch live browser rendering for `x69_lg` HEVC streams, with exact `frame_id` overlay synchronization and zero-reencode instant snapshots. | Higher local LAN bandwidth (~8–15 Mbps at 720p/20 FPS) than compressed video; well within local Wi-Fi/localhost budgets. |
| **PID vs Bang-Bang Tracking (+ Manual-Only Flight Feel)** | Smooth proportional-derivative control eliminates oscillation around deadzones on lightweight drones; manual `Precise`/`Normal`/`Aggressive` expo curves stay strictly isolated from autonomous PID math. | Requires tuning gains per environment (solved by live PID & depth-threshold sliders + presets in the SolidJS UI). |
