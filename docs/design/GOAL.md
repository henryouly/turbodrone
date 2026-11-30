# Surveillance Drone Project — Goal & System Specification

> **Related Documents:** [Roadmap](./ROADMAP.md) · [Tech Stack](./TECH_STACK.md) · [Simulation & Testing](./SIMULATION.md)
> **Based on:** TurboDrone (`x69_lg` reverse-engineered protocol stack)

## 1. Vision & Objective

Build an autonomous **primarily outdoor (yard / driveway / perimeter, with indoor capability)** **surveillance drone platform** derived from TurboDrone's reverse-engineered `x69_lg` protocol. Because the platform operates **without GPS, LiDAR, or ultrasonic rangefinders**, all spatial safety and navigation rely on the onboard **720p forward camera** and real-time computer vision. The system enables a low-cost Wi-Fi camera drone (starting with the **Loiley X69**) to:

1. **Take off into Depth-Guarded Patrol Mode** — calibrate gyro on the ground, stabilize at a safe low-altitude hover using its onboard optical-flow sensor, and actively patrol its perimeter via hover-and-scan sweeps, declarative timed perimeter loops (`Circle` / `Square` / custom legs), and visual-marker ArUco waypoints (Phase 10).
2. **Avoid Obstacles Using Monocular CV Depth Estimation** — run real-time monocular depth estimation on the 720p forward video stream to build a temporally smoothed 5-sector clearance map, allowing the Rust flight core to slow, brake, and steer around trees, fences, vehicles, and pillars without GPS or LiDAR.
3. **Detect & Classify People in Real Time** — detect humans in the 720p HEVC RTSP stream, track them persistently across frames, and match visible faces against a locally enrolled **Known-People Gallery**.
4. **Autonomously Follow Unknown Persons** — once a tracked person is classified as `Unknown`, smoothly transition into depth-guarded PID-controlled following (yaw + pitch + motorized camera tilt) while keeping a safe standoff distance, avoiding obstacles along the pursuit path, recording video evidence, and dispatching external alerts.
5. **Guarantee Deterministic Safety & Instant Human Control** — isolate safety-critical flight control, obstacle braking, watchdogs, and state management inside a **Rust backend**, expose a low-latency **SolidJS operator console** (with capability-driven controls, quick snapshot/recording, digital pan/zoom, and gentle manual takeover feel), and decouple ML inference into a **Python/gRPC microservice** (accelerated via OpenVINO Model Server in production).

---

## 2. Target Hardware & Constraints

### Primary Hardware: Loiley X69 (`x69_lg`)

| Capability | Specification (from TurboDrone `x69_lg` research) | Design Implication |
| :--- | :--- | :--- |
| **Control Plane** | UDP `172.16.11.1:23458` at **25 Hz** (`ca 47 d5 00 14 00 00 00` + 20-byte `66 14 ... 99` payload) + 1 Hz `D1` keepalive (`ca 47 d1 00 00 00 00 00`) | Rust flight loop must maintain deterministic 25 Hz TX and 1 Hz keepalive even if ML/depth inference stalls. |
| **Video Stream** | `rtsp://172.16.11.1/live/ch00_1` — **1280×720 HEVC (H.265)** over RTSP/TCP (`nobuffer`, `low_delay`) | Feeds both person/face recognition (2–8 m) and **monocular CV depth estimation**; resilient to moderate outdoor Wi-Fi interference via TCP. |
| **Camera Gimbal** | Momentary motorized tilt servo (`byte 7`, `0x08` up / `0x10` down), forward-facing only | Enables vertical scanning and face framing; because obstacles are only visible forward, non-neutral steep tilt restricts autonomous forward pitch. |
| **Positioning & Sensing** | Downward optical-flow hover only (**no GPS, no LiDAR, no sonar, no compass telemetry**) | Patrol cannot rely on GPS waypoints and cannot fly blind. Must combine **pre-flight gyro calibration** (ground-only), **forward monocular CV depth obstacle avoidance**, bounded low-altitude flight (`1.5–4 m` where optical flow tracks ground texture), and outdoor ArUco visual anchors (Phase 10). |
| **Outdoor Envelope & Battery** | Brushed motors, ~6–10 min practical flight time, no battery-percentage telemetry verified, lightweight airframe | Operate only in **calm / light-breeze conditions** (`< 3–4 m/s` wind) within strong 2.4 GHz Wi-Fi range and visual line-of-sight; enforce conservative **max flight-time watchdog** (auto-land before battery sag). |
| **Offline Development** | **Virtual Simulator / Mock Drone** (CPU 2.5D virtual yard & room with metric Z-buffer depth ground truth, wind profiles, MP4/`.mdat` replay, webcam, and wire-level X69 emulator — see [Simulation & Testing](./SIMULATION.md)) | Required so Patrol/AvoidObstacle/Follow state machines, depth shields, PID loops, ML gRPC, and SolidJS UI can be developed and stress-tested without risking hardware. |

### Hardware Abstraction
All hardware I/O lives behind Rust traits (`FlightTransport`, `VideoSource`), keeping the Loiley X69 hardware adapter (`drone-x69`) cleanly decoupled from the virtual simulator (`drone-sim`) and the autonomous flight logic. Backends expose a capability map (`camera_tilt`, `speed_control`, `calibrate`, `open_loop_patrol`, `aruco_patrol`) so `web/` renders only supported controls.

---

## 3. Core Operational Modes & State Machine

```mermaid
stateDiagram-v2
    [*] --> Idle
    Idle --> Manual: Operator Arm / Stick Input
    Idle --> Takeoff: Two-Step Arm & Start Patrol

    Takeoff --> Patrol: Hover Stabilized (warmup timer)
    Takeoff --> Manual: Operator Override
    Takeoff --> EStop: Emergency Stop

    Patrol --> AvoidObstacle: Depth Shield BLOCKED
    Patrol --> Investigate: Person Track Detected (Pending)
    Patrol --> Manual: Operator Override
    Patrol --> Landing: Stop Patrol / Max Flight Time

    AvoidObstacle --> Patrol: Center Clear (from Patrol)
    AvoidObstacle --> Follow: Center Clear (from Follow)
    AvoidObstacle --> Landing: Trapped Timeout (T_avoid) / Unattended
    AvoidObstacle --> Manual: Operator Override
    AvoidObstacle --> EStop: Emergency Stop

    Investigate --> Patrol: Classified Known / Lost
    Investigate --> Follow: Classified Unknown (mismatch or timeout)
    Investigate --> Manual: Operator Override

    Follow --> AvoidObstacle: Depth Shield BLOCKED
    Follow --> SearchLost: Target Occluded / Lost (> T_lost)
    Follow --> Patrol: Re-classified Known
    Follow --> Manual: Operator Override
    Follow --> Landing: Max Flight Time / Low Link

    SearchLost --> Follow: Unknown Re-acquired
    SearchLost --> Patrol: Search Timeout (T_search)
    SearchLost --> Manual: Operator Override

    Manual --> Patrol: Engage Patrol
    Manual --> Landing: Land Command
    Manual --> EStop: Emergency Stop

    Landing --> Idle: Touchdown Complete
    EStop --> Idle: Reset / Disarm
```

### Mode Definitions

1. **`Idle` (Ground-Only Calibration)**: Disarmed. Keepalive and video preview run, RC sticks held neutral (`128`), no motors spinning. Operators may trigger **ground-only Gyro Calibration** (`FLAG_CALIBRATE`, strictly rejected while airborne) to minimize optical-flow drift before outdoor patrol.
2. **`Takeoff` (Two-Step Arming Safety)**: Triggered only after the operator completes a two-step arming flow (**"Arm & Start Patrol"** with confirmation modal, or explicit Arm → Start Patrol). Sends `x69_lg` takeoff flag (`byte 6 | 0x01`) and stabilizes for a configurable warmup window (e.g., `2.5 s`) so optical flow locks and depth estimation initializes before autonomous motion begins.
3. **`Patrol` (Declarative `PatrolStep` Engine & Multi-Zone Presets)**:
   - Every patrol profile is represented as a declarative sequence of timed `PatrolStep` primitives (`Hold { axes, tilt, duration }`, `YawSweep`, `TiltStep`, `Dwell`) stepped **synchronously inside the 25 Hz Rust control loop** using monotonic `tokio::time::Instant` (zero background sleep threads, deterministic under tests, 1-tick `<= 40 ms` preemption).
   - Configurable patrol profiles persisted in SQLite (`patrol_zones`):
     - **360° Yard / Area Sweep**: Hover-in-place slow yaw rotation with periodic camera tilt steps and brief `Dwell` pauses (giving SCRFD/ArcFace motion-blur-free frames).
     - **Sector / Driveway / Gate Sentry**: Hover-in-place oscillating yaw sweep across a configurable arc + tilt scan + `Dwell` pauses.
     - **Depth-Guarded Perimeter Loop (`Circle` / `Square` / Custom Legs)**: Inspired by open-loop scripted maneuvers, upgraded to bounded (`<= 0.25–0.35`) declarative `PatrolStep` sequences **continuously guarded by the Rust Monocular Depth Obstacle Shield** (requires active depth stream + explicit clear-perimeter confirmation).
     - **Outdoor ArUco Visual-Anchor Loop** *(Phase 10)*: Depth-guarded visual-servoed flight between weatherproof printed ArUco markers mounted on yard structures (fence posts, garage wall, porch columns) for drift-free multi-point perimeter patrol without GPS.
4. **`AvoidObstacle` (Monocular Depth Safety Reflex)**:
   - Entered automatically from `Patrol` or `Follow` whenever the forward 5-sector monocular depth map reports `BLOCKED` (`min_center_clearance_m < d_stop`, default `1.3 m`, sustained across $N$ frames to reject noise).
   - Immediately zeroes forward pitch (`pitch <= 0.0`, with tiny bounded retreat only if `< d_retreat = 0.8 m`), yaws in place toward the widest open horizontal depth sector (`left` vs. `right`, with hysteresis to prevent oscillation) until center clearance recovers `> d_clear` (`2.2 m`) for a settle window, then resumes the interrupted `Patrol` or `Follow` state.
   - If clearance fails to recover within `T_avoid` (e.g., `6.0 s`, boxed-in / dead-end), holds safe hover, alerts the operator, and auto-lands if unattended.
5. **`Investigate` (`Pending` Target)**:
   - Triggered when YOLO + ByteTrack detects a new person track.
   - Drone pauses patrol motion (zero pitch/roll), centers the person horizontally (yaw) and vertically (camera tilt) without advancing, giving the face recognizer clean frames for up to `T_verify` seconds (default `3.0 s`).
   - If matched to an enrolled identity (`Known`) for $K$ frames → mark track `Known` (sticky for that track ID) and resume `Patrol`.
   - If face explicitly fails match threshold OR `T_verify` expires with no known match → promote track to `Unknown` and enter `Follow`.
6. **`Follow` (Depth-Guarded Autonomous Pursuit)**:
   - **Multi-Target Policy (Sticky Lock + Operator Override)**: Locks onto the currently tracked `Unknown` `track_id` until lost (`SearchLost`), preventing thrashing when multiple unknown people are visible. The operator can optionally click any other detected bounding box in `web/` to switch the active target immediately.
   - **PID Controller** (replacing TurboDrone's bang-bang [`FollowController`](../../references/backend/plugins/follow/follow_controller.py)):
     - **Yaw PID**: Drives normalized horizontal error $(x_{\text{center}} - 0.5) \to 0$ with configurable deadzone, output clamp, derivative filtering, and optional subtle obstacle-avoidance yaw bias when `CAUTION` is active.
     - **Depth-Guarded Pitch PID**: Maintains safe standoff distance based on smoothed bounding-box width/height ratio (`target_box_width`, `min_box_width`, `max_box_width`), **capped proportionally by the Depth Obstacle Shield** so the drone never pitches into a tree, fence, or parked car between itself and the subject.
     - **Camera Tilt Controller**: Pulses `x69_lg` momentary tilt up/down (`byte 7`, `0x08`/`0x10`) when vertical error $(y_{\text{center}} - 0.45)$ exceeds deadzone to keep head/face centered.
   - **Incident Recording & Alerts**: Automatically writes a crash-safe rolling pre-event + live raw HEVC recording (`5 s` pre-buffer + active follow + `3 s` post-roll in SentryShot-style `.mdat`/`.meta` format) to disk with zero encoding CPU during flight, logs an incident record in SQLite, and fires configured webhooks / Telegram alerts with a snapshot thumbnail. Operators can also trigger manual recording or instant JPEG snapshots (`POST /api/capture/photo`) at any time.
7. **`SearchLost`**:
   - If the active `Unknown` track disappears for $> T_{\text{lost}}$ (e.g., `1.0 s`), zero pitch/roll immediately, hold hover, and perform a slow yaw scan in the last known direction of motion for up to $T_{\text{search}}$ (e.g., `6.0 s`).
   - If re-acquired → resume `Follow`. Otherwise → finalize incident recording and return to `Patrol`.
8. **`Manual` & `EStop` (Safety Supremacy & Manual Flight Feel)**:
   - **Instant backend-enforced human override**: Any non-zero keyboard, gamepad, or mouse stick command received by `core/` immediately aborts `Takeoff`/`Patrol`/`AvoidObstacle`/`Investigate`/`Follow`/`SearchLost` and switches to `Manual` (never relying on the browser to stop autonomous flight).
   - **Manual Flight Feel Profiles (`Precise` / `Normal` / `Aggressive`)**: Optional exponential response curve applied **only to manual stick inputs** for smooth takeover; autonomous `Patrol`/`AvoidObstacle`/`Follow` strictly bypass manual expo so PID gains remain linear and deterministic.
   - **E-Stop (`Space` / red button)**: Immediately sends `FLAG_EMERGENCY_STOP` (`0x02`) and locks out autonomous transitions until explicitly reset.

---

## 4. Perception, Monocular Depth & Identity Model

| Stage | Component | Responsibility |
| :--- | :--- | :--- |
| **1. Monocular Depth Estimation** | **YOLO26n-depth** (`yolo26n-depth`, metric meters; `384×384` default / `320×320` fast mode; Depth Anything V2 Small Apache-2.0 fallback) | Estimate per-frame metric forward depth (in meters) from the 720p RGB stream; apply sky/ground ROI masking, near-quantile aggregation, and temporal EMA smoothing to output a **5-sector obstacle clearance map** (`left`, `center_left`, `center`, `center_right`, `right`), estimated `min_center_clearance_m`, `suggested_avoid_yaw`, `ObstacleAlert` (`CLEAR` / `CAUTION` / `BLOCKED`), and depth confidence. Optionally scale-calibrated per drone FOV/resolution via a scalar factor, person heights, or ArUco sizes. |
| **2. Person Detection** | **YOLO26n** (`yolo26n`, `320×320` person-only OpenVINO IR in prod) | Detect `person` bounding boxes (`class=0`) on 720p outdoor frames at 15–20+ FPS (proven ~20.7 FPS on Intel UHD 600 GPU via OVMS `kserve-rest-jpeg`) with strong small-target recall and low CPU/OpenVINO latency. |
| **3. Multi-Object Tracking** | ByteTrack | Assign persistent `track_id` across frames, surviving short occlusions and outdoor motion blur. |
| **4. Face Detection & Alignment** | SCRFD / RetinaFace | Run on upper-body/head crop of each `Pending` (or periodically re-checked) person track to locate face + 5 landmarks. |
| **5. Face Recognition** | ArcFace / MobileFaceNet | Compute 512-D L2-normalized embedding; compare via cosine similarity against enrolled Known-People embeddings. |
| **6. Track Identity Logic** | State Machine (in ML Service / Rust) | `Pending` → `Known(name)` when similarity $\ge \tau_{\text{match}}$ across $K$ frames (sticky for `track_id`); `Unknown` when face similarity $< \tau_{\text{match}}$ for $M$ frames OR `Pending` exceeds $T_{\text{verify}}$ seconds. |

### Deployment, Privacy & Access Boundaries
- **Standalone Repository & Host**: Developed in a brand-new standalone repository (`core/`, `server/`, `web/`) targeting **Linux (Ubuntu/Debian, no NVIDIA GPU)** — running CPU YOLO/Depth/InsightFace during local development and **OpenVINO Model Server (`openvinotoolkit/model_server`)** on Intel CPU/iGPU/NPU in production.
- **Local-First Privacy**: All face embeddings, snapshots, and recordings are stored **100% locally** (SQLite + local filesystem); no cloud upload occurs unless the operator explicitly configures external webhook/Telegram alert channels.
- **Console Access & Auth**: Runs on `localhost` / trusted private LAN with zero login friction during v1 development, adding optional **single-operator Argon2 password / session authentication** in Phase 11 (Production Hardening) for LAN/Tailscale remote access.

---

## 5. Safety Requirements & Watchdogs (Non-Negotiable)

All safety guardrails are enforced inside the **Rust backend** (never dependent on the Python ML service or browser):

1. **Inference Heartbeat Watchdog**: If the Python gRPC ML service crashes, disconnects, or takes $> 500\text{ ms}$ without returning detections while in `Follow`/`Investigate`/moving `Patrol`, Rust immediately zeroes pitch/roll/yaw (safe hover) and alerts the UI.
2. **Monocular Depth Obstacle Shield & Blind-Spot Guard**:
   - **Proportional Slowdown (`CAUTION`, `< 2.5 m`)**: Linearly scales down forward autonomous `pitch` as center clearance shrinks and gently biases yaw toward the clearest horizontal sector.
   - **Hard Brake & Steer (`BLOCKED`, `< 1.3 m`)**: Immediately clamps forward `pitch <= 0.0` and enters `AvoidObstacle` (yaw-in-place toward open forward view with hysteresis; hover/alert/auto-land if trapped `> T_avoid`).
   - **Depth-Stale / Low-Confidence Fail-Safe**: If depth inference stalls (`> 500 ms`) or reports low confidence (e.g., severe sun glare, lens washout) during any forward-translating patrol/follow mode, immediately clamp forward pitch to `0.0` (hover-in-place) rather than flying blind.
   - **Forward-Only FOV & Tilt Guard**: Because X69 has no rear/side sensors, autonomous backward retreat is strictly tiny/bounded (`<= 0.15`), lateral autonomous roll is disabled/clamped, and steep downward camera tilt clamps forward pitch until horizon view returns.
3. **Video Link Watchdog**: If the RTSP stream stalls for $> 2.0\text{ s}$ during autonomous flight, transition to safe hover, attempt RTSP reconnect, and auto-land if video does not recover within `8.0 s`.
4. **Max Flight-Time Timer**: Configurable ceiling (default `5 min` for X69 brushed battery safety) with UI warning at 80% and automatic `Landing` transition at 100%.
5. **Axis & Speed Clamping**: Autonomous modes cap maximum pitch/roll/yaw outputs (e.g., $\le 35\%$ of stick travel) and enforce hard rate-of-change (slew-rate) limits to prevent violent pitch jerks, while strictly bypassing manual expo curves.
6. **Operator Deadman / UI Disconnect Policy**: Configurable behavior if all SolidJS WebSocket clients disconnect mid-flight (default: hover & auto-land after `10 s` unless explicitly armed for unattended patrol).
7. **Ground-Only Calibration & Hardware Flag Verification**: Gyro calibration (`FLAG_CALIBRATE`) is rejected whenever airborne. Before autonomous takeoff/land is enabled on real X69 hardware, confirm `FLAG_TAKEOFF` (`0x01`), `FLAG_LAND` (`0x80`), `FLAG_CALIBRATE` (`0x04`), and `FLAG_EMERGENCY_STOP` (`0x02`) via live packet capture (noting [x69_lg.md](../research/x69_lg.md) flagged secondary one-shot bits as needing live confirmation).

---

## 6. Success Criteria (Definition of Done)

- [ ] **Simulator End-to-End (Outdoor Yard + Obstacles)**: Full `Idle → Takeoff → Patrol → AvoidObstacle → Investigate → Follow → SearchLost → Patrol` loop runs deterministically against `sim:scene` (with virtual trees/pillars/fences, wind drift, and metric Z-buffer depth scoring) with $< 120\text{ ms}$ end-to-end glass-to-overlay latency and zero obstacle collisions.
- [ ] **Monocular Depth Obstacle Avoidance**: YOLO26n-depth (`384×384` default / `320×320` fast, CPU dev / OVMS GPU IR prod) reliably detects approaching obstacles in metric meters without GPS/LiDAR, brakes forward motion before contact (`BLOCKED < 1.3 m`), steers toward the widest open sector, and fails safe to hover if depth stalls.
- [ ] **Identity Accuracy**: Enrolled known person walking in front of the camera is recognized as `Known` within `2.0 s` and ignored during patrol; an unenrolled person is classified `Unknown` and tracked smoothly.
- [ ] **Real Outdoor X69 Flight Validation**: In calm outdoor conditions (`< 3 m/s` wind, prop guards on), Loiley X69 calibrates gyro on the ground, takes off after two-step arming, holds stable patrol (hover-and-scan + depth-guarded perimeter loop), stops/steers cleanly before yard obstacles, follows an unknown test subject with sticky target lock, and stops immediately on any manual stick input or E-Stop.
- [ ] **Operator Console & Observability**: SolidJS dashboard displays synchronized video + person/face/depth overlays, supports `1×–4×` synced digital zoom/pan, instant JPEG snapshot & manual/auto `.mdat`/`.meta` recording, manual-only `Precise`/`Normal`/`Aggressive` flight feel, live PID/patrol tuning, known-people enrollment, synced clip playback, and webhook/Telegram alerts.
