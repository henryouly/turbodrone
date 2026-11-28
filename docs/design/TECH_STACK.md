# Surveillance Drone Project — Tech Stack & Architecture

> **Related Documents:** [Goal](./GOAL.md) · [Roadmap](./ROADMAP.md) · [Simulation & Testing](./SIMULATION.md)

## 1. High-Level System Architecture

The system uses a **three-process split architecture**:
1. **Rust Flight & Core Backend** — Deterministic real-time drone control, RTSP video ingest, autonomous state machine, PID controller, safety watchdogs, SQLite persistence, MP4 clip recording, external alerts, and WebSocket/REST API.
2. **Python ML Inference Service (gRPC)** — GPU/CPU vision pipeline (YOLO person detection, ByteTrack tracking, SCRFD face detection, ArcFace recognition) communicating with Rust over low-latency local gRPC.
3. **SolidJS Operator Console** — Reactive web dashboard for live video + synchronized overlays, manual/gamepad takeover, patrol configuration, live PID tuning, face enrollment, and incident playback.

```mermaid
flowchart LR
    subgraph Drone["Loiley X69 (172.16.11.1)"]
        RC["UDP :23458\n25Hz RC + 1Hz D1 Keepalive"]
        RTSP["RTSP :554\n/live/ch00_1 (720p HEVC/TCP)"]
    end

    subgraph Rust["Rust Backend — core/ (tokio + axum + tonic + sqlx)"]
        Ingest["Video Ingest\n(retina H.265 + media-ffi)"]
        FSM["Surveillance FSM +\nPID & Safety Watchdogs"]
        Flight["Flight Controller\n(25Hz UDP Task)"]
        Rec["Crash-Safe .mdat/.meta\nHEVC Recorder"]
        Alerts["Alert Dispatcher\n(Webhook / Telegram)"]
        DB[("SQLite\n(sqlx)")]
        WS["REST + WebSocket Hub\n(Binary JPEG + JSON Overlays)"]
    end

    subgraph Python["Python ML Orchestrator — server/ (gRPC over Linux UDS)"]
        Backend["ModelBackend\n(Dev: Local CPU | Prod: OVMS KServe gRPC)"]
        Track["ByteTrack + Face Align +\nIdentity FSM + ArUco"]
        Gallery[("Local Face Embeddings\n& Photos")]
    end

    subgraph OVMS["OpenVINO Model Server (Prod — KServe v2 gRPC :9000)"]
        Models["OpenVINO IR Models\n(YOLO · SCRFD · ArcFace)"]
    end

    subgraph Frontend["SolidJS Operator Console — web/"]
        Canvas["Synced Video + SVG Overlay"]
        Controls["Manual / Gamepad / Patrol / E-Stop"]
        Tuning["Live PID & Zone Config"]
        Enroll["Known-People Enrollment\n& Incident Playback"]
    end

    RTSP --> Ingest
    Flight --> RC
    Ingest -- "gRPC AnalyzeFrame\n(JPEG + frame_id)" --> Backend
    Backend <.. "Prod: KServe v2 gRPC" ..> Models
    Backend --> Track
    Track <--> Gallery
    Track -- "Tracks + Identities" --> FSM
    FSM --> Flight
    FSM --> Rec
    FSM --> Alerts
    FSM <--> DB
    Ingest -- "Binary JPEG (frame_id)" --> WS
    FSM -- "JSON Overlays + Telemetry" --> WS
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
| **HTTP / WebSocket Server** | `axum` + `tower-http` | Ergonomic REST endpoints (`/api/...`), typed WebSocket handlers (`/ws/video`, `/ws/control`, `/ws/telemetry`), CORS, and static asset/clip serving. |
| **gRPC Client** | `tonic` + `prost` + `tonic-build` | Zero-copy protobuf codegen communicating with `server/` over a **Linux Unix Domain Socket** (`/tmp/surveillance-ml.sock`) for minimal local latency. |
| **Serialization & Config** | `serde`, `serde_json`, `toml` / `figment`, `dotenvy` | Strongly typed configs for drone protocol, PID gains, patrol zones, and alert webhooks. |
| **Authentication (Phase 11)** | `argon2` + signed HTTP-only session cookie / bearer token | Optional single-operator login when exposing `web/` over LAN or Tailscale (disabled by default on localhost during dev). |
| **Logging & Diagnostics** | `tracing`, `tracing-subscriber`, `tracing-appender` | Structured JSON logs with rotation and per-task latency/jitter spans. |

### Video Ingest, Decoding & Recording (SentryShot-Style In-Process Rust)
| Concern | Recommended Approach | Why |
| :--- | :--- | :--- |
| **RTSP HEVC Ingest** | **`retina`** (`scottlamb/retina`, pure-Rust async RTSP/TCP with `h265` depacketizer) | Zero external `ffmpeg` CLI subprocess; waits for IDR keyframe, extracts VPS/SPS/PPS extradata, and fans out raw compressed HEVC packets via `tokio::sync::broadcast` to the recorder and on-demand decoder. |
| **On-Demand HEVC Decode & Scale** | Thin custom **`libavcodec` / `libswscale` FFI crate** (`core/crates/media-ffi`, modeled on SentryShot's `sentryshot_ffmpeg_h264`/`sentryshot_scale`) | Links only the minimal C decoder/scaler APIs (no monolithic `ffmpeg-next`), runs inside `spawn_blocking` with **Intel VA-API (`vaapi`)** hardware decode + software CPU fallback only for subscribers needing pixels. |
| **Fast JPEG Encode** | `turbojpeg` (`libjpeg-turbo` bindings) | Encodes decoded 720p frames to JPEG in ~1–2 ms on CPU for `/ws/video` and gRPC `AnalyzeFrame`. |
| **Crash-Safe Rolling Recorder** | Compressed HEVC ring buffer (`5 s` IDR-aligned in RAM) → continuous **`<clip_id>.mdat` + `<clip_id>.meta`** files | Inspired by SentryShot's recording engine: zero encoding CPU during flight, binary-searchable 25-byte sample index (`flags`, `pts`, `dts_offset`, `duration`, `offset`, `size`), and **100% crash-safe** on E-Stop or `SIGKILL`. |
| **On-The-Fly Playback Muxer** | Pure-Rust fMP4 (`moof`/`mdat`) muxer reading `.mdat`/`.meta` (+ optional `libavcodec` `h264_vaapi` / `libx264` transcode fallback) | Generates seekable MP4 fragments dynamically for HTTP `Range` playback; serves native HEVC fMP4 to HEVC-capable browsers or transcodes on-the-fly (`h264_vaapi` / `libx264 ultrafast`) when a browser lacks HEVC `<video>` support. |

### Drone Protocol, Control & Persistence
| Concern | Recommended Crate / Pattern | Why |
| :--- | :--- | :--- |
| **Drone UDP Transport** | `tokio::net::UdpSocket` behind a `FlightTransport` trait | Cleanly implements `X69LgTransport` (28-byte wrapped `ca 47 d5 00` packets @ 25 Hz + 1 Hz `D1` keepalive) and `SimulatorTransport` (see [Simulation & Testing](./SIMULATION.md)). |
| **PID Control & Kinematics** | Custom pure-Rust `pid` module (with derivative low-pass filter, anti-windup, deadzone, slew-rate limiter) | Zero-dependency, deterministic, unit-testable, and supports live hot-reloading of gains from the SolidJS UI. |
| **Database** | `sqlx` with **SQLite** (WAL mode) | Single-file zero-ops persistence for known people metadata, patrol zones, PID presets, incident logs, alert deliveries, and clip paths. |
| **External Alerts** | `reqwest` (with `rustls-tls`) | Async HTTP POST for generic JSON webhooks (Discord/Slack/Home Assistant) and Telegram Bot API (`sendPhoto` with incident snapshot). |

### Rust Workspace Layout
```text
core/
├── Cargo.toml                  # Workspace root
├── proto/
│   └── vision.proto            # Shared gRPC contract (Rust + Python)
└── crates/
    ├── drone-core/             # FlightTransport trait, RC models, PID, Safety Watchdogs, FSM
    ├── drone-x69/              # Loiley X69 UDP RC + retina H.265 RTSP source
    ├── drone-sim/              # Webcam/MP4 video source + 2D/3D simulated drone physics
    ├── vision-client/          # tonic gRPC client (UDS) + latest-frame drop slot
    ├── media-ffi/              # Minimal libavcodec/libswscale FFI (vaapi/sw decode + optional h264_vaapi/libx264)
    ├── media/                  # retina ingest fan-out, turbojpeg, .mdat/.meta recorder, fMP4 muxer + sidecar
    ├── storage/                # sqlx SQLite migrations & repositories
    └── server/                 # axum binary (REST, Range fMP4 API, WS hub, alert engine, Argon2 auth)
```

---

## 3. Python ML Service (`server/`) & OpenVINO Model Server (Prod)

`server/` exposes a single stable `vision.proto` gRPC contract to `core/` while abstracting neural-network execution behind a pluggable `ModelBackend` interface (`ML_BACKEND=local_cpu` in dev vs `ML_BACKEND=ovms` in prod):

| Concern | Dev (`ML_BACKEND=local_cpu`) | Prod (`ML_BACKEND=ovms`) | Why |
| :--- | :--- | :--- | :--- |
| **Inference Engine** | Local CPU (`ultralytics` CPU + `onnxruntime` CPU) | **[OpenVINO Model Server](https://github.com/openvinotoolkit/model_server)** (`openvino/model_server:latest` or `latest-gpu` with `/dev/dri`) via KServe v2 gRPC (`tritonclient.grpc` on `:9000`) | Zero-setup CPU workflow during dev; C++ OpenVINO IR (FP16/INT8) execution with Intel CPU/iGPU/NPU acceleration in prod without changing `core/` or `web/`. |
| **gRPC Frontend** | `grpcio` over Linux UDS (`/tmp/surveillance-ml.sock`) | Same `server/` UDS gRPC service acting as stateful tracker/gallery orchestrator calling OVMS | Keeps ByteTrack, face alignment, Known-People NumPy gallery, and ArUco outside OVMS while offloading all CNN forward passes to OVMS. |
| **Person Detection** | `ultralytics` **YOLOv11n** / **YOLOv8n** (`imgsz=320`/`416`, CPU) | Exported **OpenVINO IR** (`.xml`/`.bin`, FP16/INT8) served by OVMS | Fast person detection (`classes=[0]`), proven in TurboDrone's [`FollowPlugin`](../../references/backend/plugins/follow/follow_plugin.py), easily hitting 15–30+ FPS on Intel CPU/iGPU under OVMS. |
| **Multi-Object Tracking** | `supervision` (`sv.ByteTrack`) | Same (in `server/`) | Lightweight Kalman-filter association keeping `track_id` stable across occlusions. |
| **Face Detection & Recognition** | `insightface` (`buffalo_sc` — **SCRFD** + **ArcFace**) on CPU `onnxruntime` | SCRFD & ArcFace exported to **OpenVINO IR** served by OVMS (5-point alignment + cosine match in `server/`) | Lightweight `buffalo_sc` (`w600k_mbf`) runs comfortably on CPU in dev and accelerates cleanly under OVMS in prod. |
| **ArUco Marker Detection (Phase 10.1)** | `opencv-contrib-python` (`cv2.aruco`) | Same (in `server/`) | Built-in pose estimation (`estimatePoseSingleMarkers` / `solvePnP`) for drift-free visual waypoint patrol. |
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

message AnalyzeFrameRequest {
  uint64 frame_id = 1;
  int64 timestamp_ms = 2;
  bytes jpeg_data = 3;         // 720p JPEG (fast over localhost/UDS, ~40-80 KB)
  bool detect_aruco = 4;       // Enabled during ArUco waypoint patrol (Phase 10.1)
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

message AnalyzeFrameResponse {
  uint64 frame_id = 1;
  float inference_ms = 2;
  repeated TrackedPerson persons = 3;
}
```

> **Backpressure rule:** Rust uses a **latest-frame-only slot** (capacity 1, overwrite-on-new) feeding the gRPC worker. If inference takes 40 ms while video arrives at 30 FPS (33 ms), stale frames are dropped before gRPC—preventing unbounded latency buildup.

---

## 4. SolidJS Frontend Stack (`web/`)

| Concern | Recommended Tool | Why |
| :--- | :--- | :--- |
| **Framework** | **SolidJS** + TypeScript + **Vite** | Fine-grained reactivity updates bounding-box overlays, telemetry gauges, and PID readouts at 30 Hz without React virtual-DOM diffing overhead. |
| **Routing & Data** | `@solidjs/router` + `@tanstack/solid-query` | Clean multi-view navigation (Live Console, Known People, Incidents, Settings) and cached REST calls. |
| **Styling & Components** | **Tailwind CSS v4** + **Kobalte** (accessible headless Solid primitives) + `lucide-solid` | Fast, dark-mode operator UI with accessible sliders, dialogs, and switches for PID/zone configuration. |
| **Video Rendering** | HTML5 `<canvas>` + `createImageBitmap(blob)` fed by WebSocket binary frames | Accepts `[8-byte u64 frame_id][JPEG bytes]` over `/ws/video`, draws to canvas with zero DOM thrashing, and pairs each painted `frame_id` with its matching overlay payload so bounding boxes never drift ahead/behind video. |
| **Overlay Rendering** | Synchronized `<svg>` layer over `<canvas>` | Crisp, resolution-independent bounding boxes (green = `Known`, amber = `Pending`, red = `Unknown`), track IDs, deadzone crosshair, and virtual horizon/tilt gauge. |
| **Clip Playback** | HTML5 `<video>` (on-the-fly fMP4 from `.mdat`/`.meta` with HTTP `206` Range seeking + optional `h264_vaapi`/`libx264` fallback) + `<svg>` sidecar replay | Scrubs crash-safe raw HEVC recordings cleanly while replaying frame-aligned `.events.jsonl` bounding boxes and FSM state markers. |
| **Manual Input** | Keyboard (`WASD` + Arrows + `PageUp`/`PageDown` + `Space` E-Stop) + HTML5 Gamepad API | Replicates and improves on TurboDrone's [`useControls.ts`](../../references/frontend/src/hooks/useControls.ts), firing immediate manual takeover over `/ws/control`. |

---

## 5. Wire Protocols & Synchronization

### WebSocket Endpoints (Rust ↔ SolidJS)
1. **`/ws/video` (Binary, Server → Client)**:
   - Binary frame format: `[u64 big-endian frame_id (8 bytes)][raw JPEG bytes]`.
   - Server maintains a size-2 dropping channel per client so slow browsers never stall the flight loop.
2. **`/ws/telemetry` (JSON, Server → Client, ~20–30 Hz)**:
   - Carries `{ frame_id, fsm_state, active_target_track_id, persons: [...], axes, camera_tilt, recording, flight_timer_s, fps_video, fps_ml, rtt_ms, warnings }`.
   - SolidJS matches `overlays.frame_id` against the latest rendered video `frame_id` (falling back to latest overlay if ML lags by 1–2 frames).
3. **`/ws/control` (JSON, Bidirectional)**:
   - Client sends stick axes (`30 Hz`), one-shot commands (`arm`, `takeoff`, `land`, `estop`, `set_mode`, `select_target`, `set_patrol_zone`, `set_speed_tier`), and live PID parameter updates.

### SQLite Core Schema (`storage/migrations/`)
- `known_people (id TEXT PK, name TEXT, notes TEXT, created_at DATETIME)`
- `face_embeddings (id TEXT PK, person_id TEXT FK, image_path TEXT, embedding BLOB, created_at DATETIME)`
- `patrol_zones (id TEXT PK, name TEXT, mode TEXT, yaw_speed REAL, sweep_duration_s REAL, tilt_angles_json TEXT, waypoints_json TEXT, is_default BOOL)`
- `pid_profiles (id TEXT PK, name TEXT, yaw_kp REAL, yaw_ki REAL, yaw_kd REAL, pitch_kp REAL, pitch_ki REAL, pitch_kd REAL, target_box_width REAL, deadzone_x REAL, deadzone_y REAL, max_output REAL)`
- `incidents (id TEXT PK, started_at DATETIME, ended_at DATETIME, track_id INT, duration_s REAL, clip_id TEXT, snapshot_path TEXT, disposition TEXT, notes TEXT, created_at DATETIME)`
- `incident_events (id INTEGER PK, incident_id TEXT FK, kind TEXT, payload_json TEXT, created_at DATETIME)`
- `alert_channels (id TEXT PK, kind TEXT, config_json TEXT, triggers_json TEXT, enabled BOOL, cooldown_s INT)`
- `alert_deliveries (id INTEGER PK, incident_id TEXT FK, channel_id TEXT FK, status TEXT, error_msg TEXT, delivered_at DATETIME)`

---

## 6. Key Architecture Tradeoffs & Rationale

| Decision | Chosen Approach | Tradeoff Accepted |
| :--- | :--- | :--- |
| **Rust + Python gRPC split + OVMS prod backend** | Keeps flight safety deterministic in Rust (`core/`), enables fast zero-setup CPU dev in `server/`, and swaps to C++ OpenVINO Model Server (KServe v2 gRPC) in prod via `ML_BACKEND=ovms` with zero changes to `core/` or `web/`. | Adds one extra container/process (`ovms`) in production (supervised and health-checked in Phase 11). |
| **SentryShot-style `retina` + `media-ffi` + `.mdat`/`.meta`** | Pure-Rust RTSP/TCP H.265 ingest, zero `ffmpeg` CLI subprocesses, zero recording CPU during flight, and crash-proof sample-indexed storage. | Requires maintaining a minimal `libavcodec`/`libswscale` FFI crate and on-the-fly fMP4 muxing (with `h264_vaapi`/`libx264` fallback for Linux browsers lacking HEVC playback). |
| **WebSocket Binary JPEG** | Simple, zero-codec-mismatch live browser rendering for `x69_lg` HEVC streams, with exact `frame_id` overlay synchronization. | Higher local LAN bandwidth (~8–15 Mbps at 720p/20 FPS) than compressed video; well within local Wi-Fi/localhost budgets. |
| **PID vs Bang-Bang Tracking** | Smooth proportional-derivative control eliminates oscillation around deadzones on lightweight drones. | Requires tuning gains per environment (solved by live PID sliders + presets in the SolidJS UI). |
