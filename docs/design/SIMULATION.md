# Surveillance Drone Project — Testing & Simulation Architecture

> **Related Documents:** [Goal](./GOAL.md) · [Tech Stack](./TECH_STACK.md) · [Roadmap](./ROADMAP.md) · [X69 Protocol Research](../research/x69_lg.md)

## 1. Why Testing This Stack Needs a Purpose-Built Strategy

Testing an autonomous outdoor surveillance drone without GPS or LiDAR is fundamentally harder than testing a standard web service because **both tracking and obstacle avoidance are closed through the camera**:

- **Static video mocks break down at Phase 5 & Phase 10.** A looped MP4 or desk webcam (`references/backend/protocols/debug_video_protocol.py`) is ideal for open-loop tests (RTSP/JPEG transport, YOLO/ByteTrack, Depth Anything V2 approach benchmarks, ArcFace enrollment, `.mdat`/`.meta` recording, fMP4 playback). However, when the drone yaws left to avoid a tree, pitches forward, or tilts the camera up, a static MP4 keeps the obstacle or person frozen in place — the depth shield and PID controller saturate and never converge.
- **Coordinate-only mocks bypass the vision stack.** Injecting synthetic `(x, y, width)` detections and sector depths directly into `core/` validates `ObstacleShield` and PID math quickly, but skips real JPEG encoding, Linux UDS gRPC backpressure, Depth Anything V2 sky/ground masking, YOLO/ByteTrack occlusion handling, SCRFD/ArcFace face alignment, `cv2.aruco` pose estimation, and `frame_id` overlay synchronization.
- **Heavy 3D simulators (Gazebo, AirSim, Isaac Sim) are a poor fit here.** The target host is Linux **without an NVIDIA GPU (CUDA)**, and low-poly simulator mannequins do not reliably exercise real **InsightFace SCRFD + ArcFace** facial embeddings.
- **Physical Loiley X69 outdoor flight is scarce and fragile.** Brushed motors have ~6–10 min battery life, no battery telemetry, wind sensitivity, and real outdoor crash risk (trees, fences, concrete) — ~85–90% of engineering iteration and CI regression testing must run deterministically offline without spinning props.

### Core Design Principles

1. **Layered fidelity, minimal weight:** Pair millisecond deterministic physics tests with a **CPU-native 2.5D pinhole virtual yard/room renderer** (`sim:scene`) that renders textured outdoor scenes (trees, fence posts, vehicles, real human/face sprites, perspective-warped ArUco markers) **plus an exact metric Z-buffer depth map** at 30 FPS without a GPU.
2. **Test real production code paths:** Exercise real `core/` Rust tasks, real `server/` UDS gRPC inference (YOLO + Depth Anything V2 + SCRFD + ArcFace), real SQLite WAL storage, real `.mdat`/`.meta` files, and real `web/` SolidJS controls. Mock **only at external boundaries** (virtual drone physics, mock RTSP/UDP wire emulator, local `wiremock` alert receivers).
3. **Deterministic time over wall-clock sleeps:** Use `tokio::time::pause()` and stepped simulation clocks so 5-minute flight timers, 10-second disconnect watchdogs, `500 ms` depth-stale shields, and 60-second patrol missions execute in milliseconds with zero flakiness.
4. **Record once on hardware, replay 1,000 times offline:** Because Phase 6 stores raw HEVC `.mdat`/`.meta` captures, real outdoor Loiley X69 flights (including sun glare, wind wobble, and tricky yard foliage) feed directly back into `sim:replay` and the wire-level X69 emulator as zero-loss regression fixtures.
5. **Hard hardware safety interlock:** All automated tests, CI runs, and agent verification harnesses default to `DRONE_TYPE=sim` with run-scoped disposable isolation (`DATA_DIR`, ephemeral HTTP port, unique UDS socket). Physical `DRONE_TYPE=x69_lg` flight requires explicit human opt-in (`ALLOW_HARDWARE_X69=1`) and follows a bench-to-flight safety ladder.

---

## 2. Five-Layer Testing & Simulation Architecture

```mermaid
flowchart TB
    subgraph L4["Layer 4: Full-Stack E2E, OVMS Parity, Soak & HIL"]
        E2E["Playwright + verify-surveillance-drone\n(docs/evidence/phase-X/)"]
        Parity["OVMS Parity & 30-Min Chaos/Soak\n(local_cpu vs ovms, kill -9, RSS/FD)"]
        HIL["Physical Loiley X69 Ladder\n(H0 Bench -> H1 Manual -> H2 Outdoor Auto)"]
    end

    subgraph L3["Layer 3: Wire-Level Virtual X69 Emulator (sim-x69-emu)"]
        UdpEmu["Loopback UDP :23458\n28-byte packet & 1Hz D1 validator"]
        RtspEmu["Mock RTSP/TCP H.265 Server\n/live/ch00_1 + Fault Injector"]
    end

    subgraph L2["Layer 2: Vision-in-the-Loop Simulator (core/crates/drone-sim)"]
        Scene["sim:scene — CPU 2.5D Pinhole Yard & Room\n(Obstacles + Z-Buffer Depth GT + Face Sprites + ArUco)"]
        Replay["sim:replay — MP4 / .mdat+.meta\n(Deterministic fixture & X69 capture replay)"]
        Webcam["sim:webcam — Local V4L2 Camera\n(Interactive desk testing)"]
    end

    subgraph L1["Layer 1: Headless Closed-Loop Plant + Synthetic Perception"]
        Plant["X69 Kinematic/Wind Plant + Depth/Vision Latency Buffer\n(100x faster-than-real-time sweeps)"]
    end

    subgraph L0["Layer 0: Fast Deterministic Unit & Property Tests"]
        Unit["Rust cargo test (tokio::time::pause) · Python pytest · SolidJS vitest"]
    end

    L0 --> L1 --> L2 --> L3 --> L4
```

### Layer 0 — Fast Deterministic Unit & Property Tests (`< 15 s`)

Pure in-process tests with zero network sockets, zero real video decode, and deterministic simulated clocks:

| Component | Test Targets | Key Techniques |
| :--- | :--- | :--- |
| **`core/crates/drone-core`** | Stick clamping/NaN guards, deadzones, speed tiers (`0.55/0.75/1.0`), manual-only `FlightFeel` expo isolation, exhaustive FSM transition matrix (including `AvoidObstacle` & ground-only `calibrate`), two-step arming guard, declarative `PatrolStep` engine (`360° Sweep`, `Sector Sentry`, depth-guarded `Circle`/`Square`), `ObstacleShield` (`CAUTION`/`BLOCKED`/hysteresis/trapped timeout/depth-stale/tilt-down guards), PID anti-windup/derivative filter/slew-rate clamping, sticky target lock + `select_target`, all safety watchdogs (video stall `2s`/`8s`, flight timer `80%`/`100%`, WS disconnect `10s`, ML/depth timeout `500ms`) | `tokio::time::pause()` + `advance()`; property/table-driven state transition assertions |
| **`core/crates/drone-x69`** | Exact byte-for-byte parity with [`test_x69_lg_protocol.py`](../../references/backend/tests/test_x69_lg_protocol.py): `ca 47 d5 00` wrapper, LE length `20`, `66 14 ... 99`, XOR checksum (`bytes 2..18`), one-shot flag auto-clear, momentary tilt bits (`0x08`/`0x10`) | Golden byte-vector assertions |
| **`core/crates/media`** | IDR-aligned `5 s` pre-event ring buffer, `.mdat`/`.meta` 25-byte record read/write, post-roll merge, truncated-tail `SIGKILL` recovery, FIFO quota eviction, pure-Rust fMP4 `ftyp`/`moov`/`moof`/`mdat` box validity, `.events.jsonl` offset alignment | Synthetic HEVC Annex-B/GOP generator (no camera needed) |
| **`core/crates/storage`** | SQLite WAL migrations, CRUD (`patrol_zones.steps_json` / `waypoints_json` / `avoidance_config_json`), FK cascading deletes (`known_people → face_embeddings`, `incidents → incident_events`), secret masking (`alert_channels`), concurrent read/write safety | Ephemeral temp-file SQLite DBs (`tempfile::TempDir`) |
| **`core/crates/server`** | `/api/capabilities`, `/api/capture/photo`, manual `/api/recording/{start,stop}`, alert cooldown & per-track deduplication engine, HTTP `206` Range header parser, clip-ID path-traversal rejection (`../`), Argon2 auth middleware (`401` vs session cookie) | `tower::ServiceExt::oneshot`, `tokio::time::pause()`, `wiremock` |
| **`server/` (Python)** | 5-sector depth ROI sky/ground masking, near-quantile pooling, EMA smoothing, washout low-confidence detection, track identity FSM (`Pending → Known` sticky after $K$ frames; `Pending → Unknown` after $M$ misses or `T_verify`), NumPy cosine matcher speed/accuracy, ByteTrack association glue, letterbox/NMS/5-point alignment math | `pytest` with synthetic depth maps, detections & unit embeddings |
| **`web/` (SolidJS)** | Binary `/ws/video` `[u64 frame_id][JPEG]` `DataView` parser, `frame_id` overlay sync ring buffer + stale fallback, 5-sector depth HUD alert mapping, synced `1×–4×` zoom/pan coordinate math, keyboard/Gamepad axis mapper + `Space` E-Stop dispatch, `ClipPlayer` HEVC probe & binary-search sidecar lookup | `vitest` + `@solidjs/testing-library` |

---

### Layer 1 — Headless Closed-Loop Kinematic Plant + Synthetic Perception (`< 5 s`)

Runs the real `drone-core` FSM, declarative `PatrolStep` Engine, `ObstacleShield`, PID Follow controller, and ArUco Waypoint engine directly against `SimulatorTransport` in accelerated step mode (`dt = 40 ms` per tick, matching the `25 Hz` X69 loop):

- **What it unlocks:** Running 100+ randomized outdoor missions (Monte Carlo parameter sweeps across latency `40–120 ms`, wind gusts, monocular depth scale error `±20%`, optical-flow drift, target walking speeds, yard trees/fences, sudden retreats, occlusions, and marker losses) in seconds inside `cargo test`.
- **Synthetic Perception & Depth Projection:** Projects 3D world actors, ArUco markers, and **yard obstacles (trees, pillars, fences, vehicles)** through the simulated pinhole camera `(fx, fy, cx, cy)` into normalized `TrackedPerson`, `ArucoMarker`, and **5-sector `DepthSummary`** structs, adding configurable depth scale noise (`±20%`), bounding-box jitter (`±1%`), missed-frame dropouts (`5%`), and **pipeline transport/ML delay** (`1–3` ticks) to verify collision-free closed-loop stability before touching pixels.
- **Quantitative Pass Assertions:**
  - Zero obstacle collisions across randomized yard layouts (`Circle`/`Square`/ArUco patrol + `Follow`) even under `±20%` depth scale error and `x69_outdoor_breeze` gusts.
  - Convergence time into deadzone (`< 2.5 s` from `x = 0.85`), overshoot `< 15%`, zero limit-cycle oscillation or left-right avoidance thrashing.
  - Hard invariant checks on every tick: autonomous axes strictly `<= 0.35`, slew rate within configured ceiling, forward `pitch <= 0.0` within 1 tick of `BLOCKED` or stale depth (`> 500 ms`), pitch drops to `0.0` within 1 tick of `SearchLost`, manual stick `>= 0.05` switches to `Manual` in `<= 1` tick from every autonomous state.

---

### Layer 2 — Vision-in-the-Loop (VIL) Simulator (`core/crates/drone-sim`)

`DRONE_TYPE=sim` implements `FlightTransport` (`SimulatorTransport`) paired with three selectable `VideoSource` modes via `SIM_VIDEO_MODE`:

| Mode | Input Source | Closed-Loop? | Primary Use Cases |
| :--- | :--- | :---: | :--- |
| **`sim:scene`** | CPU-rendered 2.5D virtual outdoor yard / indoor room responding live to simulated `(x, y, z, yaw, camera_tilt)` + exact Z-buffer depth ground truth | **Yes** | Phase 3.4 Depth Anything V2 evaluation, Phase 5 Outdoor Patrol + Depth Obstacle Avoidance + PID Follow, Phase 10 ArUco Waypoint Patrol, full-stack Playwright E2E, soak tests |
| **`sim:replay`** | Looped MP4 **or** real recorded `.mdat`/`.meta` clips (deterministic pacing or frame-step) | No (open-loop) | Phase 1 video hub, Phase 3–4 ML/depth/TAR/FAR benchmarks, Phase 6–7 recording/playback regression using real outdoor X69 footage |
| **`sim:webcam`** | Local V4L2 USB/laptop webcam | Manual | Quick desk experiments enrolling your own face, testing hand-held depth obstacle blocking, or waving printed ArUco markers |

#### How `sim:scene` Works (Zero-GPU Photo-Realistic Closed-Loop Rendering + Z-Buffer Depth GT)

Rather than requiring CUDA or a 3D engine, `sim:scene` renders crisp `1280×720` RGB frames **and an exact metric Z-buffer** on CPU in `~2–5 ms/frame` (easily sustaining 30 FPS alongside CPU ML):

1. **Virtual Outdoor Yard / Room Backdrop:** Projects a sky-to-horizon gradient, textured grass/driveway ground plane, perimeter fencing, trees/trunks, porch columns, parked vehicles (or an indoor room / 360° equirectangular panorama) through a pinhole camera matching the Loiley X69's ~78° horizontal FOV, rotated by `(drone.yaw, drone.pitch_visual, drone.camera_tilt_deg)`.
2. **Real-Face Persona Billboards (Actors):**
   - Each virtual person (`alice` enrolled Known, `bob` Unknown, `carol` second Unknown) holds a world position `(px, py)`, heading `actor_yaw`, height (`1.72 m`), and a small multi-view sprite pack:
     - **Frontal / Slight-Angle Sprite** (real open-license / synthetic human portrait + torso): rendered when the actor faces within `±60°` of the drone → genuinely triggers **YOLO `person` + SCRFD 5-point landmarks + ArcFace 512-D embeddings**!
     - **Profile Sprite** (`60°–115°`): tests partial-profile detection and lower face-quality rejection.
     - **Back-of-Head Sprite** (`> 115°`): triggers **YOLO `person`** with `face_visible = false` → genuinely tests Phase 4.2 sticky `Known` retention and `T_verify` (`3.0 s`) back-turned `Pending → Unknown` promotion!
   - Apparent height and width scale inversely with 3D camera-space depth $Z_c$, so pitching forward makes the person larger in frame (feeding the Pitch standoff PID) and pitching backward shrinks them.
3. **Depth-Sorted 3D Obstacles & Metric Z-Buffer Ground Truth:** Virtual trees, fence posts, vehicles, pillars, and walls are z-sorted against actors and written into a per-frame metric Z-buffer. This simultaneously:
   - Occludes actors realistically (testing ByteTrack ID preservation and `SearchLost`),
   - Feeds real outdoor obstacle geometry to **Depth Anything V2 Small** in `server/` during closed-loop VIL tests, and
   - Emits exact ground-truth 5-sector clearances per frame so automated harnesses can score predicted monocular depth accuracy and verify zero collisions!
4. **Perspective-Warped ArUco Markers (Phase 10):** Crisp generated `DICT_4X4_50` markers (`id = 0, 1, 2, ...`) placed at 3D fence/wall coordinates are projected via 4-corner homography into the frame so real `cv2.aruco` in `server/` computes accurate live marker IDs, pixel centers, and monotonic distance/yaw pose estimates as the drone flies `A → B → C → A`.
5. **Configurable Outdoor Optical Perturbations:** Optional horizontal motion blur proportional to `|yaw_rate|`, sun-glare / exposure washout injection (testing `OBSTACLE_UNKNOWN` depth-confidence fail-safe), and JPEG quantization quality matching X69's 720p feed.
6. **Per-Frame Ground-Truth Sidecar:** Every rendered `frame_id` emits exact ground truth `{ drone_pose, gt_sector_clearance_m, actors: [{ id, true_identity, visible_bbox, occlusion_ratio, face_facing_camera }], markers: [{ id, visible_corners, distance_m }] }` to test harnesses for automated recall, IoU, depth clearance error, track-ID stability, and PID tracking-error scoring.

> **Implementation note:** `sim:scene` can live directly in `core/crates/drone-sim` as a pure-Rust software rasterizer (using `image` / `imageproc` / tiny projective scanline homography + `turbojpeg`), avoiding any Python/OpenCV dependency inside `core/` and keeping `cargo test` self-contained.

---

### Layer 3 — Wire-Level Virtual X69 Emulator (`sim-x69-emu`) & Fault Injection

`drone-sim` validates application logic behind the `FlightTransport`/`VideoSource` traits, **not** `core/crates/drone-x69` (UDP framing) or `core/crates/media` (`retina` RTSP/TCP H.265 depacketizer + `media-ffi` decoder). To test the **exact production `DRONE_TYPE=x69_lg` binary path** offline in CI, we add a small standalone wire emulator (`core/crates/sim-x69-emu` or integration test binary):

```mermaid
flowchart LR
    subgraph Core["core/ (Running in DRONE_TYPE=x69_lg mode!)"]
        X69RC["X69LgTransport\n(25Hz UDP + 1Hz D1)"]
        Retina["retina RTSP/TCP Client\n+ media-ffi + .mdat/.meta"]
    end

    subgraph Emu["sim-x69-emu (127.0.0.1 ephemeral ports)"]
        UdpRx["UDP Protocol Validator\n(magic, length, XOR, jitter, flags)"]
        Plant["Shared X69 Kinematic Plant"]
        RtspTx["Local HEVC RTSP/TCP Server\n(/live/ch00_1)"]
        Fault["Programmable Fault Injector\n(stalls, corrupt NALs, disconnects)"]
    end

    X69RC -- "28-byte UDP packets\n+ 8-byte D1 keepalive" --> UdpRx
    UdpRx --> Plant
    Plant --> RtspTx
    Fault -. "drop / stall / corrupt" .-> RtspTx
    RtspTx -- "720p H.265 over RTSP/TCP" --> Retina
```

- **Protocol Assertions (Continuous):** Every UDP datagram from `core/` is validated for wrapper magic (`ca 47 d5 00`), little-endian length (`0x14`), frame markers (`0x66 ... 0x99`), XOR checksum (`bytes[2..18]`), 25 Hz cadence (`40 ms ± 5 ms`), 1 Hz `D1` keepalive (`ca 47 d1 00 00 00 00 00`), one-shot flag duration (including ground-only `FLAG_CALIBRATE`), and momentary camera tilt bits (`0x08`/`0x10`).
- **HEVC RTSP/TCP Stream:** Feeds pre-encoded 720p H.265 Annex-B fixtures (including real captured outdoor X69 `.mdat`/`.meta` files!) or live-encoded `sim:scene` frames over RTSP/TCP (`mediamtx` or minimal Rust RTSP/RTP-HEVC responder).
- **Programmable Fault Injection:**
  - **RTSP Blackout (`2.5 s`):** Proves `core/` enters safe hover at `2.0 s` and `retina` auto-reconnects cleanly on IDR keyframe without manual restart.
  - **Extended RTSP Blackout (`9.0 s`):** Proves `core/` escalates from safe hover to `Landing` at `8.0 s`.
  - **Truncated / Corrupt HEVC NALs:** Proves `media-ffi` discards corrupted GOPs cleanly, recovers on next IDR, and never crashes or leaks memory.
  - **External Service Faults:** Combined with `wiremock` (HTTP `500` twice then `200`, permanent timeout) and `SIGKILL` on `server/` or `ovms` containers to test Phase 8 and Phase 11 recovery end to end.

---

### Layer 4 — Full-Stack System E2E, OVMS Parity, Chaos/Soak & HIL

1. **Automated E2E & Evidence Collection (`.agents/skills/verify-surveillance-drone/`):**
   - Generated via `create-verification-skill` once Phase 1 boots and kept accurate via `maintain-verification-skill`.
   - Always boots an **isolated verification instance**: ephemeral HTTP port, unique UDS socket (`/tmp/surveillance-ml-verify-<run_id>.sock`), fresh temp `DATA_DIR`, PID manifest (`.pids`) for leak-free cleanup, and `DRONE_TYPE=sim`.
   - Drives real operator flows in Playwright + API/gRPC checks and archives every milestone's required evidence under `docs/evidence/phase-X/`.
2. **Dev CPU vs. Prod OVMS Parity Suite (Phase 11.1):**
   - Replays the identical golden evaluation corpus (outdoor obstacles, person crossing, frontal/profile/back-turned faces, ArUco markers) through `ML_BACKEND=local_cpu` and `ML_BACKEND=ovms` (against `openvino/model_server` on `:9000`).
   - Enforces automated parity gates: YOLO person bbox IoU $\ge 0.95$, ArcFace cosine similarity delta $\le 0.01$, Depth Anything V2 5-sector clearance error $\le 10\%$ with 100% `BLOCKED` alert agreement, 100% identity FSM decision agreement, and measurable p95 latency reduction on OVMS.
3. **30-Minute Soak & Chaos Runner (Phase 11.4):**
   - Drives `sim:scene` + `core/` + `server/` + `ovms` + built `web/` continuously for 30 minutes with yard obstacles and scheduled `Unknown` intrusions every 2 minutes (exercising depth avoidance, `.mdat`/`.meta` recording, quota FIFO eviction, `.events.jsonl`, mock alerts, and SQLite WAL checkpoints).
   - Injects 3 live faults mid-run (`kill -9` on `ovms`, `kill -9` on `server/`, `5 s` RTSP drop) and collects `/metrics` + `/proc/<pid>` time series asserting flat RSS (`< 5%` drift post-warmup), flat open FD count, bounded SQLite WAL size, and 25 Hz RC loop jitter p99 `< 5 ms`.
4. **Physical Loiley X69 Bench & Outdoor Flight Safety Ladder (HIL):** Documented in Section 8.

---

## 3. Simulated Loiley X69 Plant Model (`SimulatorTransport`)

To avoid PID gains and obstacle-avoidance margins that only work on an idealized magic drone, `SimulatorTransport` models the Loiley X69's outdoor & indoor physical traits at `25 Hz` (`dt = 0.04 s`):

$$v_{\text{body}}(t + \Delta t) = v_{\text{body}}(t) + \frac{\Delta t}{\tau_v}\bigl(v_{\max} \cdot s_{\text{tier}} \cdot u_{\text{stick}}(t - d_{\text{cmd}}) - v_{\text{body}}(t)\bigr) + \eta_{\text{drift}} + R(-\psi)\,w_{\text{wind}}(t)$$

$$\omega_{\text{yaw}}(t + \Delta t) = \omega_{\text{yaw}}(t) + \frac{\Delta t}{\tau_\omega}\bigl(\omega_{\max} \cdot u_{\text{yaw}}(t - d_{\text{cmd}}) - \omega_{\text{yaw}}(t)\bigr)$$

$$\theta_{\text{cam}}(t + \Delta t) = \operatorname{clamp}\!\bigl(\theta_{\text{cam}}(t) + \dot{\theta}_{\text{servo}} \cdot u_{\text{tilt}} \cdot \Delta t,\; \theta_{\min},\; \theta_{\max}\bigr)$$

| Parameter | Default (`x69_outdoor_calm` / `x69_indoor_nominal`) | Stress Profiles (`x69_outdoor_breeze` / `high_latency` / `sluggish_tilt`) | Rationale |
| :--- | :--- | :--- | :--- |
| **Max horizontal speed** $v_{\max}$ | `1.4 m/s` (scaled by speed tier `0.55 / 0.75 / 1.0`) | `1.0–1.8 m/s` | Matches lightweight brushed quadcopter speed envelope |
| **Horizontal velocity lag** $\tau_v$ | `0.30 s` | `0.45 s` | Captures body tilt inertia + optical-flow damping |
| **Outdoor wind disturbance** $w_{\text{wind}}(t)$ | `0.05 m/s` calm / `0.0 m/s` indoor | `0.35 m/s` steady + `0.25 m/s` Ornstein-Uhlenbeck gusts | Stress-tests depth stopping distance and outdoor PID drift recovery |
| **Max yaw rate** $\omega_{\max}$ | `90 deg/s` | `65–110 deg/s` | Realistic yaw authority for `AvoidObstacle` steering |
| **Yaw lag** $\tau_\omega$ | `0.15 s` | `0.25 s` | Models rotor torque response |
| **Optical-flow drift** $\eta_{\text{drift}}$ | `0.02 m/s` random walk | `0.10 m/s` random walk | Exposes PID integral windup and open-loop perimeter drift |
| **Altitude hold + bob** $z(t)$ | `1.60 m ± 0.04 m` (`0.3 Hz` sinusoid) | `±0.10 m` | Tests vertical camera-tilt deadzone resilience outdoors |
| **Takeoff warmup ramp** | `0.0 m → 1.60 m` over `2.5 s` | `3.5 s` | Verifies Phase 5.2 post-takeoff hover warmup wait |
| **Camera tilt servo** $\dot{\theta}_{\text{servo}}$ | `22 deg/s`, range `[-45°, +10°]`, `1.5°` backlash | `12 deg/s`, `4°` backlash | Models `x69_lg` momentary `0x08`/`0x10` servo without position feedback |
| **Loop pipeline delay** $d_{\text{cmd}} + d_{\text{vis}}$ | `60 ms` (2 ticks) | `120–160 ms` (3–4 ticks) | Critical for catching delay-induced braking overshoot & PID oscillation before outdoor flight |
| **Simulated battery / E-Stop** | Linear `5 min` timer; E-Stop cuts thrust immediately | Low-voltage `15%` thrust droop after `4 min` | Validates flight-time watchdog and emergency drop behavior |

---

## 4. Declarative Scenarios & Interactive Sim Control

### Declarative Scenario Files (`tests/fixtures/scenarios/*.toml`)

Complex multi-actor outdoor missions are expressed as reproducible TOML scenarios so the exact same mission can run in headless CI (Layer 1), Vision-in-the-Loop (Layer 2), and Playwright E2E (Layer 4):

```toml
[scenario]
name = "outdoor_yard_patrol_avoid_and_follow"
seed = 42
physics_profile = "x69_outdoor_breeze"
duration_s = 50.0

[world]
environment = "outdoor_yard"
bounds_m = [16.0, 16.0, 6.0]
initial_drone_pose = { x = 0.0, y = 0.0, z = 0.0, yaw_deg = 0.0, tilt_deg = 0.0 }
obstacles = [
  { id = "oak_tree_1",   kind = "tree",   min = [0.2, 3.0, 0.0], max = [0.9, 3.7, 4.5] },
  { id = "porch_pillar", kind = "pillar", min = [2.4, 2.2, 0.0], max = [2.8, 2.6, 3.0] },
  { id = "north_fence",  kind = "fence",  min = [-8.0, 7.5, 0.0], max = [8.0, 7.8, 2.0] }
]

[[actors]]
id = "alice"
sprite_pack = "persona_alice"
enrolled_name = "Alice"          # Auto-enrolled in Known People for scenario setup
keyframes = [
  { t = 6.0,  x = -1.2, y = 3.5, yaw_deg = 180.0 }, # Faces drone -> Pending -> Known
  { t = 10.0, x = -1.2, y = 3.5, yaw_deg = 0.0   }, # Turns back -> must remain sticky Known
  { t = 14.0, x = -6.0, y = 3.5, yaw_deg = 0.0   }  # Exits FOV
]

[[actors]]
id = "bob"
sprite_pack = "persona_bob"      # Unenrolled -> Unknown
keyframes = [
  { t = 18.0, x = 1.6, y = 4.2, yaw_deg = 180.0 }, # Enters right of oak_tree_1 -> Follow + Depth Shield
  { t = 24.0, x = 0.4, y = 1.8, yaw_deg = 180.0 }, # Approaches closely -> Bounded pitch retreat
  { t = 29.0, x = 2.6, y = 3.2, yaw_deg = 90.0  }, # Steps behind porch_pillar -> Occlusion / SearchLost
  { t = 32.0, x = 1.8, y = 3.6, yaw_deg = 180.0 }, # Re-emerges -> Re-acquire Follow
  { t = 38.0, x = 7.0, y = 6.5, yaw_deg = 0.0   }  # Leaves -> SearchLost timeout -> Patrol
]

[[actors]]
id = "carol"
sprite_pack = "persona_carol"    # Second Unknown crossing closer while Bob is locked
keyframes = [
  { t = 26.0, x = -1.2, y = 2.6, yaw_deg = 90.0 },
  { t = 28.5, x =  1.2, y = 2.6, yaw_deg = 90.0 }  # Verifies sticky target lock on Bob
]

[[aruco_markers]]
id = 0
pos = [0.0, 7.45, 1.60]
normal = [0.0, -1.0, 0.0]
size_m = 0.25
```

### Dual Clock Execution Modes

- **Accelerated Step Mode (Headless CI):** `sim.step(40ms)` advances physics, wind gusts, scenario keyframes, and `tokio::time::advance()` in lockstep — zero timing flakes, bit-reproducible trajectories.
- **Real-Time Paced Mode (VIL / Browser E2E / Interactive Dev):** Runs the actual 25 Hz RC loop and 20–30 FPS frame producer on wall clock.

### Simulator-Only Control API & Top-Down Mini-Map (Strictly Gated)

When (and **only** when) `DRONE_TYPE=sim` is active, `core/` mounts `/api/sim/*` routes (returning `404 Not Found` whenever `DRONE_TYPE=x69_lg`):

- `GET /api/sim/state` — current ground-truth drone pose, FOV frustum, 5-sector GT clearances, obstacle boxes, actor positions, ArUco poses, wind vector, and active scenario clock.
- `POST /api/sim/scenario` — load/reset a scenario file or set physics profile (`x69_outdoor_breeze`, `high_latency`, etc.).
- `POST /api/sim/actors` / `PATCH /api/sim/actors/:id` — spawn, teleport, turn, or hide a virtual person live.
- `POST /api/sim/faults` — trigger a timed RTSP blackout, sun-glare depth washout, artificial ML delay, or packet-drop window.

In `web/`, when `/api/sim/state` is available, an optional collapsible **Sim Inspector Drawer** renders a **top-down 2D yard/room mini-map** (drone position + FOV cone, trees/fences/pillars, actor positions, ArUco markers, and live fault/actor trigger buttons). This lets developers visually debug `ObstacleShield` detours, PID convergence, and ArUco patrol without leaving the operator console, and lets Playwright E2E scripts orchestrate deterministic scene events **without cheating** any product code path.

---

## 5. Test Fixtures, Golden Datasets & Record-to-Replay Loop

To keep the Git repository fast while maintaining realistic vision and media tests, fixtures are split into two tiers:

| Tier | Location | Size Budget | Contents |
| :--- | :--- | :--- | :--- |
| **Committed Golden Fixtures** | `tests/fixtures/` (tracked in Git) | `< 5 MB` total | • Generated `DICT_4X4_50` ArUco marker PNGs<br>• Tiny synthetic 720p HEVC Annex-B / fMP4 test clips (`2–5 s`) for `media` tests<br>• Compact outdoor obstacle-approach clips (tree/fence/wall approach + clear side) for Phase 3.4 Depth Anything V2 unit tests<br>• 3–4 compact open-license / synthetic multi-angle persona sprite sets (`front`, `profile`, `back`) for `sim:scene` & ArcFace unit tests<br>• Declarative TOML scenario files (`scenarios/*.toml`)<br>• Golden `x69_lg` byte-vector JSON from TurboDrone tests |
| **Local Hardware Capture Corpus** | `data/test_corpus/` (gitignored, checksummed via `manifest.json`) | Unbounded (local disk) | • Real outdoor Loiley X69 `.mdat` + `.meta` + `.events.jsonl` clips recorded during Phase 2–6 (including trees, fences, bright sun/glare, grass/concrete)<br>• Labeled multi-person crossing / occlusion / obstacle-approach evaluation clips for Phase 3–4 depth/TAR/FAR and Phase 11 OVMS parity benchmarks |

### The Record-to-Replay Regression Loop

Because Phase 6 records raw compressed HEVC directly into `.mdat`/`.meta`:
1. Any tricky real-world outdoor incident on the physical Loiley X69 (e.g., severe motion blur, backlight/sun glare washing out depth, tricky foliage/fence slats, wind wobble, brief Wi-Fi HEVC drop) is already saved verbatim on disk as `<clip_id>.mdat` + `<clip_id>.meta`.
2. Copying that pair into `data/test_corpus/` lets `sim:replay` or `sim-x69-emu` replay the **exact raw HEVC bit-stream** offline through `retina` → `media-ffi` → `server/` (both `local_cpu` and `ovms`) → `core/` FSM, turning every real flight failure into a permanent offline regression test.

---

## 6. Incremental Build-Out Across Roadmap Phases (Phases 1–11)

Do **not** build the entire simulation stack up front in Phase 1. Build each simulation/test capability exactly when its corresponding roadmap phase needs it:

| Roadmap Phase | Simulation & Test Capabilities Added | Unlocked Verification |
| :--- | :--- | :--- |
| **Phase 1 — Foundation & Simulator** | `core/crates/drone-sim` skeleton: `SimulatorTransport` (basic 2D/3D pose + tilt + E-Stop), `sim:replay` (MP4/synthetic pattern), `sim:webcam`; Rust WS hub integration test; `vitest` + Playwright skeleton | Offline `<canvas>` video, keyboard/gamepad HUD, per-client dropping queue, `< 60 ms` local latency |
| **Phase 2 — X69 Hardware & Safety** | `sim-x69-emu` (loopback UDP `:23458` validator + mock HEVC RTSP server with kill/restart fault injection); `tokio::time::pause()` watchdog clock suite; hardware packet-capture checklist | `x69_lg` byte parity, 25 Hz/1 Hz cadence, IDR resync & reconnect `< 5 s`, all Phase 2.4 watchdogs + live Phase 2.2 flag verification |
| **Phase 3 — Person/Face & Monocular Depth** | Mock slow/killable gRPC server for backpressure & `500 ms` ML watchdog; labeled multi-person, frontal/profile/back-turned, and outdoor obstacle-approach fixture clips; `pytest` recall/depth/latency evaluator | Queue depth `<= 1`, `500 ms` watchdog hover, person/face recall $\ge 90\%/95\%$, monotonic depth approach & open-sector accuracy $\ge 90\%$, synced `1×–4×` zoom/pan + `/api/capture/photo` |
| **Phase 4 — Known People Recognition** | Curated same-person / impostor face verification pairs; 3-clip identity FSM suite (known + back-turn, unknown frontal, unknown back-turn `T_verify`); restart-persistence integration test | TAR $\ge 95\%$, FAR $\le 1\%$, sticky `Known`, SQLite + `ReloadGallery` restart survival |
| **Phase 5 — Outdoor Patrol, Depth Shield & PID Follow** | Upgrade `SimulatorTransport` with X69 wind/lag/drift/delay plant + outdoor profiles; build **Layer 1 headless step harness** (with noisy synthetic 5-sector depth) + **Layer 2 `sim:scene` 2.5D outdoor yard renderer + metric Z-buffer depth GT** + TOML scenario runner + `/api/sim/*` mini-map | 100× fast `ObstacleShield`/PID/FSM sweeps, zero-collision Vision-in-the-Loop `Calibrate → Arm → Patrol → AvoidObstacle → Known → Unknown → SearchLost → Manual` dry run before outdoor X69 flight |
| **Phase 6 — Recording** | Synthetic HEVC GOP stream generator; `SIGKILL` subprocess truncation harness; manual `REC` toggle + temp-dir quota eviction harness; RC jitter profiler during disk writes | IDR `5 s` pre-roll, post-roll merge, crash-safe `.mdat`/`.meta` recovery, `< 5 ms` RC jitter |
| **Phase 7 — Playback** | `ffprobe` validation helper (native HEVC + `?codec=h264`); HTTP `206` Range & traversal security tests; Playwright `<video>` + `<svg>` sidecar sync test; `.mdat`/`.meta` feedback into `sim:replay` | `< 300 ms` start, `< 200 ms` Range seek, `±1` frame overlay sync |
| **Phase 8 — Alert** | `wiremock` Webhook & Telegram multipart receivers with fault sequences (`500`, `500`, `200`; timeout); simulated-clock cooldown/dedup tests | Delivery `< 3 s`, cooldown suppression, zero flight-loop impact on unreachable channels |
| **Phase 9 — Incident Log** | Full lifecycle SQLite + disk-orphan assertion suite (`.mdat`, `.meta`, `.events.jsonl`, `.jpg`); Playwright triage + "Enroll as Known Person" loop against `sim:scene` | End-to-end detection → record → alert → triage → enroll → next pass classifies `Known` → cascading delete |
| **Phase 10 — Outdoor ArUco Waypoint Patrol** | Add perspective-warped `DICT_4X4_50` fence/post markers to outdoor `sim:scene`; `A → B → C → A` waypoint + mid-leg obstacle detour + `Unknown` preemption + missing-marker scenarios | Ordered waypoint arrival with depth detour, `< 200 ms` preemption into `Follow` and automatic leg resumption |
| **Phase 11 — Production Hardening (OVMS)** | Dockerized OVMS parity runner (`local_cpu` vs `ovms` across YOLO, SCRFD/ArcFace, Depth Anything V2); Argon2 auth test suite; 30-minute automated chaos & soak harness (`kill -9` on `server/`/`ovms`, `5 s` RTSP drop, RSS/FD/WAL/jitter sampler) | YOLO IoU $\ge 0.95$, ArcFace delta $\le 0.01$, Depth clearance error $\le 10\%$ & 100% `BLOCKED` agreement, `< 20 s` cold start, `< 5%` RSS drift, `< 5 ms` RC jitter p99, 100% fault self-healing |

---

## 7. Execution Tiers, Isolation & Verification Skill Integration

### Command Tiers (`justfile` Targets)

| Tier | Command | Runtime Budget | Environment Needed | Scope |
| :--- | :--- | :---: | :--- | :--- |
| **Tier 1 (TDD / Pre-Commit)** | `just test-fast` | `< 15 s` | Local Rust + Python + Node | Layer 0 unit tests + Layer 1 headless closed-loop `ObstacleShield`/PID/FSM sweeps |
| **Tier 2 (Integration & VIL)** | `just test-int` | `1–3 min` | Local CPU + headless Chromium | Rust integration (`ws_hub`, `storage`, `wiremock`, `sim-x69-emu`), `pytest -m ml_cpu`, `sim:scene` outdoor VIL mission, Playwright E2E |
| **Tier 3 (Phase Gate)** | `just verify-phase <X>` | `5–10 min` (`35 min` for Phase 11 soak) | Isolated stack (+ Docker OVMS for Phase 11) | Runs `.agents/skills/verify-surveillance-drone/` and emits `docs/evidence/phase-X/` |
| **Tier 4 (HIL Hardware Sign-Off)** | Manual checklist | Operator-attended | Physical Loiley X69 (`172.16.11.1`) | Bench & calm-wind outdoor flight evidence for Phases 2, 3, 4, 5, 10 |

### Mandatory Run Isolation Contract

Every Tier 2 and Tier 3 run must enforce clean isolation (matching `.agents/skills/create-verification-skill/` and `.agents/skills/maintain-verification-skill/`):
- **Fresh temporary `DATA_DIR`** (`mktemp -d`) containing an empty SQLite DB and `clips/` directory (verifying migrations from scratch).
- **Ephemeral HTTP port** (`HTTP_PORT=0` or dynamically allocated free port) and **unique Linux UDS socket** (`/tmp/surveillance-ml-verify-<run_id>.sock`).
- **PID-scoped cleanup** using a run manifest (`.pids`) — never broad `pkill`, and never deleting `docs/evidence/phase-X/`.
- **Continuous Skill Maintenance:** Once Phase 1 lands, run `create-verification-skill` to generate `.agents/skills/verify-surveillance-drone/`; after each milestone, run `maintain-verification-skill` to audit feature-map drift against `core/`, `server/`, `web/`, and `ovms/`.

---

## 8. Sim-to-Real Gap Analysis & Physical X69 Outdoor Safety Ladder

Simulation catches ~85–90% of regressions, but honesty about the **sim-to-real gap** is essential for safe outdoor flight without GPS or LiDAR.

### What Simulation Proves vs. What Only Physical Hardware Proves

| Domain | Proven Reliably in Simulation | Must Be Proven on Physical Loiley X69 |
| :--- | :--- | :--- |
| **Protocol & Media** | Byte framing, XOR checksum, 25 Hz cadence/jitter, `retina` H.265 depacketizing, IDR resync, `.mdat`/`.meta` recording & crash recovery, fMP4 HTTP `206` playback | Exact undocumented firmware responses to `FLAG_TAKEOFF` (`0x01`), `FLAG_LAND` (`0x80`), `FLAG_CALIBRATE` (`0x04`), `FLAG_EMERGENCY_STOP` (`0x02`) (Phase 2.2); real outdoor X69 Wi-Fi RF range & TCP stall patterns |
| **Control & Safety** | FSM logic, two-step arming, ground-only calibration lockout, `ObstacleShield` braking/hysteresis/depth-stale fail-safe, PID sign/clamping/slew/anti-windup, manual-only flight feel, sticky target lock, manual supremacy, all watchdogs | Real wind-gust pushback vs. X69 thrust authority, real optical-flow drift over grass/concrete/gravel at `1.5–4 m`, ground effect, brushed-motor thrust sag over 5 minutes, actual tilt servo speed & deadband |
| **Vision, Depth & Recognition** | Pipeline integration, backpressure, ByteTrack/identity FSM transitions, synthetic-yard Z-buffer depth scoring, CPU vs. OVMS numerical parity, ArUco pose math | Real X69 lens distortion, rolling shutter, outdoor sun-glare / auto-exposure transitions, monocular depth accuracy on real yard foliage/fences/thin branches/glass, live motion blur on moving human faces outdoors |
| **Operations & Storage** | SQLite migrations/FKs, alert deduplication/retries, incident triage/cascading delete, Argon2 auth, 30-min RSS/FD leak freedom, `kill -9` supervision | Real LAN/Wi-Fi dual-interface routing (host connected to X69 Wi-Fi AP `172.16.11.1` while serving `web/` or sending external alerts over Ethernet/second NIC) |

### Physical Hardware Safety Ladder (Never Automated Unattended)

1. **Stage H0 — Bench & Hand-Held Outdoor Walk-Test (Props Off / Disconnected):**
   - Verify UDP `23458` flag bits (including `FLAG_CALIBRATE`) via Wireshark capture (Phase 2.2) and 3-minute 720p HEVC RTSP stability.
   - Walk outdoors holding the powered drone (props off) toward real yard trees, fences, and parked cars to verify **Depth Anything V2** 5-sector clearance reliably transitions `CLEAR → CAUTION → BLOCKED` under real sunlight before ever flying autonomously (Phase 3.4–3.5).
   - Run hand-held person/face detection & Known-People enrollment tests (Phases 3 & 4).
2. **Stage H1 — Low-Hover Manual Outdoor Flight (Calm Wind `< 3 m/s`, Prop Guards On):**
   - Level surface ground gyro calibration, manual takeoff, stable low-altitude (`1.5–2.5 m`) optical-flow hover over textured ground, all 4 axes (`Precise` feel), camera tilt, normal land, and low-altitude `Space` E-Stop (Phase 2 E2E).
3. **Stage H2 — Supervised Outdoor Autonomous Flight (Pre-Flight Gate):**
   - Mandatory checklist before every autonomous X69 test (Phases 5 & 10):
     1. Exact PID profile, depth thresholds (`d_caution`, `d_stop`, `d_clear`), and patrol zone passed a `sim:scene` dry run under `x69_outdoor_breeze` and `high_latency`.
     2. Calm/light-breeze conditions (`< 3 m/s` wind), dry visual line-of-sight area free of thin overhead wires/power lines, textured ground, fresh battery, prop guards installed, flight-time ceiling `<= 5 min`, autonomous axis clamp `<= 35%`.
     3. Live 5-sector depth HUD verified green/responsive before arming; start first obstacle tests against a soft/safe test obstacle (cardboard/foam) before trees/fences.
     4. Ground-only **Calibrate Gyro** completed on a flat surface; operator finger poised on `Space` (E-Stop) and manual stick ready for instant takeover.

---

## 9. Explicit Non-Goals

- **No Gazebo / AirSim / Unreal / Isaac Sim:** Too heavy for a non-CUDA Linux workstation and counterproductive for real InsightFace facial recognition testing.
- **No `sleep()`-driven timing tests:** Watchdog, cooldown, obstacle-avoidance timeout, and flight-timer tests must use `tokio::time::pause()` or stepped clocks, never wall-clock sleeps.
- **No test-only bypass endpoints in flight safety logic:** `/api/sim/*` controls only the *virtual environment* (actors, yard obstacles, wind, faults) and is compiled/routed out in `x69_lg` mode; tests never bypass two-step arming, `ObstacleShield`, PID clamping, or real ML inference to turn green.
