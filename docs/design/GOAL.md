# Surveillance Drone Project — Goal & System Specification

> **Related Documents:** [Roadmap](./ROADMAP.md) · [Tech Stack](./TECH_STACK.md) · [Simulation & Testing](./SIMULATION.md)
> **Based on:** TurboDrone (`x69_lg` reverse-engineered protocol stack)

## 1. Vision & Objective

Build an autonomous indoor / small-yard **surveillance drone platform** derived from TurboDrone's reverse-engineered `x69_lg` protocol. The system enables a low-cost Wi-Fi camera drone (starting with the **Loiley X69**) to:

1. **Take off into Patrol Mode** — stabilize at a safe hover altitude using its onboard optical-flow sensor and actively scan its environment using 360° yaw sweeps and motorized camera tilt (with visual-marker ArUco waypoint navigation in a later phase).
2. **Detect & Classify People in Real Time** — detect humans in the 720p HEVC RTSP stream, track them persistently across frames, and match visible faces against a locally enrolled **Known-People Gallery**.
3. **Autonomously Follow Unknown Persons** — once a tracked person is classified as `Unknown`, smoothly transition into PID-controlled following (yaw + pitch + motorized camera tilt) while keeping a safe standoff distance, recording video evidence, and dispatching external alerts.
4. **Guarantee Deterministic Safety & Instant Human Control** — isolate safety-critical flight control, watchdogs, and state management inside a **Rust backend**, expose a low-latency **SolidJS operator console**, and decouple ML inference into a **Python/gRPC microservice**.

---

## 2. Target Hardware & Constraints

### Primary Hardware: Loiley X69 (`x69_lg`)

| Capability | Specification (from TurboDrone `x69_lg` research) | Design Implication |
| :--- | :--- | :--- |
| **Control Plane** | UDP `172.16.11.1:23458` at **25 Hz** (`ca 47 d5 00 14 00 00 00` + 20-byte `66 14 ... 99` payload) + 1 Hz `D1` keepalive (`ca 47 d1 00 00 00 00 00`) | Rust flight loop must maintain deterministic 25 Hz TX and 1 Hz keepalive even if ML inference stalls. |
| **Video Stream** | `rtsp://172.16.11.1/live/ch00_1` — **1280×720 HEVC (H.265)** over RTSP/TCP (`nobuffer`, `low_delay`) | High enough resolution for indoor/short-range face recognition (2–6 m); resilient to moderate Wi-Fi packet loss via TCP. |
| **Camera Gimbal** | Momentary motorized tilt servo (`byte 7`, `0x08` up / `0x10` down) | Enables vertical scanning during patrol and keeping faces/torsos framed during follow without aggressive altitude changes. |
| **Positioning** | Downward optical-flow hover only (**no GPS, no LiDAR, no sonar telemetry**) | Patrol cannot rely on GPS waypoints; must use bounded hover-and-scan sweeps (Phase 5) and ArUco visual markers (Phase 10). |
| **Propulsion & Battery** | Brushed motors, ~6–10 min practical flight time, no battery-percentage telemetry verified | Must enforce a conservative **max flight-time watchdog** (auto-land before battery sag) and keep indoor prop guards on. |
| **Offline Development** | **Virtual Simulator / Mock Drone** (CPU 2.5D virtual room, MP4/`.mdat` replay, webcam, and wire-level X69 emulator — see [Simulation & Testing](./SIMULATION.md)) | Required so Patrol/Follow state machines, PID loops, ML gRPC, and SolidJS UI can be developed and tested without flying hardware. |

### Hardware Abstraction
All hardware I/O lives behind Rust traits (`FlightTransport`, `VideoSource`), keeping the Loiley X69 hardware adapter (`drone-x69`) cleanly decoupled from the virtual simulator (`drone-sim`) and the autonomous flight logic.

---

## 3. Core Operational Modes & State Machine

```mermaid
stateDiagram-v2
    [*] --> Idle
    Idle --> Manual: Operator Arm / Stick Input
    Idle --> Takeoff: Start Patrol

    Takeoff --> Patrol: Hover Stabilized (timer / altitude)
    Takeoff --> Manual: Operator Override
    Takeoff --> EStop: Emergency Stop

    Patrol --> Investigate: Person Track Detected (Pending)
    Patrol --> Manual: Operator Override
    Patrol --> Landing: Stop Patrol / Max Flight Time

    Investigate --> Patrol: Classified Known / Lost
    Investigate --> Follow: Classified Unknown (mismatch or timeout)
    Investigate --> Manual: Operator Override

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

1. **`Idle`**: Disarmed. Keepalive and video preview run, RC sticks held neutral (`128`), no motors spinning.
2. **`Takeoff` (Two-Step Arming Safety)**: Triggered only after the operator completes a two-step arming flow (**"Arm & Start Patrol"** with confirmation modal, or explicit Arm → Start Patrol). Sends `x69_lg` takeoff flag (`byte 6 | 0x01`) and stabilizes for a configurable warmup window (e.g., `2.5 s`) so optical flow locks before autonomous yaw/pitch begins.
3. **`Patrol` (Hover-and-Scan & Multi-Zone Presets)**:
   - Supports configurable patrol profiles from the SolidJS UI:
     - **360° Room Sweep**: Slow, steady yaw rotation with periodic camera tilt steps (horizon → slight down → horizon).
     - **Sector / Doorway Sentry**: Oscillates yaw back and forth across a configurable sweep window (e.g., timed left/right sweep) + tilt scan.
     - **ArUco Waypoint Loop** *(Phase 10)*: Visual-servoed flight between printed ArUco markers for multi-room/corridor patrol without GPS.
4. **`Investigate` (`Pending` Target)**:
   - Triggered when YOLO + ByteTrack detects a new person track.
   - Drone pauses patrol yaw sweep, centers the person horizontally (yaw) and vertically (camera tilt) without advancing aggressively, giving the face recognizer clean frames for up to `T_verify` seconds (default `3.0 s`).
   - If matched to an enrolled identity (`Known`) for $K$ frames → mark track `Known` (sticky for that track ID) and resume `Patrol`.
   - If face explicitly fails match threshold OR `T_verify` expires with no known match → promote track to `Unknown` and enter `Follow`.
5. **`Follow` (Autonomous Pursuit)**:
   - **Multi-Target Policy (Sticky Lock + Operator Override)**: Locks onto the currently tracked `Unknown` `track_id` until lost (`SearchLost`), preventing thrashing when multiple unknown people are visible. The operator can optionally click any other detected bounding box in `web/` to switch the active target immediately.
   - **PID Controller** (replacing TurboDrone's bang-bang [`FollowController`](../../references/backend/plugins/follow/follow_controller.py)):
     - **Yaw PID**: Drives normalized horizontal error $(x_{\text{center}} - 0.5) \to 0$ with configurable deadzone, output clamp, and derivative filtering.
     - **Pitch PID**: Maintains safe standoff distance based on smoothed bounding-box width/height ratio (`target_box_width`, `min_box_width`, `max_box_width`), backing up if the subject approaches too closely.
     - **Camera Tilt Controller**: Pulses `x69_lg` momentary tilt up/down (`byte 7`, `0x08`/`0x10`) when vertical error $(y_{\text{center}} - 0.45)$ exceeds deadzone to keep head/face centered.
   - **Incident Recording & Alerts**: Automatically writes a crash-safe rolling pre-event + live raw HEVC recording (`5 s` pre-buffer + active follow + `3 s` post-roll in SentryShot-style `.mdat`/`.meta` format) to disk with zero encoding CPU during flight, logs an incident record in SQLite, and fires configured webhooks / Telegram alerts with a snapshot thumbnail.
6. **`SearchLost`**:
   - If the active `Unknown` track disappears for $> T_{\text{lost}}$ (e.g., `1.0 s`), zero pitch/roll immediately, hold hover, and perform a slow yaw scan in the last known direction of motion for up to $T_{\text{search}}$ (e.g., `6.0 s`).
   - If re-acquired → resume `Follow`. Otherwise → finalize incident recording and return to `Patrol`.
7. **`Manual` & `EStop` (Safety Supremacy)**:
   - **Instant human override**: Any non-zero keyboard, gamepad, or mouse stick command from the SolidJS UI immediately aborts `Patrol`/`Investigate`/`Follow`/`SearchLost` and switches to `Manual`.
   - **E-Stop (`Space` / red button)**: Immediately sends `FLAG_EMERGENCY_STOP` (`0x02`) and locks out autonomous transitions until explicitly reset.

---

## 4. Unknown Person Detection & Identity Model

| Stage | Component | Responsibility |
| :--- | :--- | :--- |
| **1. Person Detection** | YOLO (YOLOv11n / YOLOv8n) | Detect `person` bounding boxes (`class=0`) on 720p frames at 15–30 FPS. |
| **2. Multi-Object Tracking** | ByteTrack | Assign persistent `track_id` across frames, surviving short occlusions and motion blur. |
| **3. Face Detection & Alignment** | SCRFD / RetinaFace | Run on upper-body/head crop of each `Pending` (or periodically re-checked) person track to locate face + 5 landmarks. |
| **4. Face Recognition** | ArcFace / MobileFaceNet | Compute 512-D L2-normalized embedding; compare via cosine similarity against enrolled Known-People embeddings. |
| **5. Track Identity Logic** | State Machine (in ML Service / Rust) | `Pending` → `Known(name)` when similarity $\ge \tau_{\text{match}}$ across $K$ frames (sticky for `track_id`); `Unknown` when face similarity $< \tau_{\text{match}}$ for $M$ frames OR `Pending` exceeds $T_{\text{verify}}$ seconds. |

### Deployment, Privacy & Access Boundaries
- **Standalone Repository & Host**: Developed in a brand-new standalone repository (`core/`, `server/`, `web/`) targeting **Linux (Ubuntu/Debian, no NVIDIA GPU)** — running CPU YOLO/InsightFace during local development and **OpenVINO Model Server (`openvinotoolkit/model_server`)** on Intel CPU/iGPU/NPU in production.
- **Local-First Privacy**: All face embeddings, snapshots, and recordings are stored **100% locally** (SQLite + local filesystem); no cloud upload occurs unless the operator explicitly configures external webhook/Telegram alert channels.
- **Console Access & Auth**: Runs on `localhost` / trusted private LAN with zero login friction during v1 development, adding optional **single-operator Argon2 password / session authentication** in Phase 11 (Production Hardening) for LAN/Tailscale remote access.

---

## 5. Safety Requirements & Watchdogs (Non-Negotiable)

All safety guardrails are enforced inside the **Rust backend** (never dependent on the Python ML service or browser):

1. **Inference Heartbeat Watchdog**: If the Python gRPC ML service crashes, disconnects, or takes $> 500\text{ ms}$ without returning detections while in `Follow`/`Investigate`, Rust immediately zeroes pitch/roll/yaw (safe hover) and alerts the UI.
2. **Video Link Watchdog**: If the RTSP stream stalls for $> 2.0\text{ s}$ during autonomous flight, transition to safe hover, attempt RTSP reconnect, and auto-land if video does not recover within `8.0 s`.
3. **Max Flight-Time Timer**: Configurable ceiling (default `5 min` for X69 brushed battery safety) with UI warning at 80% and automatic `Landing` transition at 100%.
4. **Axis & Speed Clamping**: Autonomous modes cap maximum pitch/roll/yaw outputs (e.g., $\le 35\%$ of stick travel indoors) and enforce hard rate-of-change (slew-rate) limits to prevent violent pitch jerks.
5. **Operator Deadman / UI Disconnect Policy**: Configurable behavior if all SolidJS WebSocket clients disconnect mid-flight (default: hover & auto-land after `10 s` unless explicitly armed for unattended patrol).
6. **Hardware Flag Verification**: Before autonomous takeoff/land is enabled on real X69 hardware, confirm `FLAG_TAKEOFF` (`0x01`), `FLAG_LAND` (`0x80`), and `FLAG_EMERGENCY_STOP` (`0x02`) via live packet capture (noting [x69_lg.md](../research/x69_lg.md) flagged secondary one-shot bits as needing live confirmation).

---

## 6. Success Criteria (Definition of Done)

- [ ] **Simulator End-to-End**: Full `Idle → Takeoff → Patrol → Investigate → Follow → SearchLost → Patrol` loop runs deterministically against a webcam/MP4 simulator with $< 120\text{ ms}$ end-to-end glass-to-overlay latency.
- [ ] **Identity Accuracy**: Enrolled known person walking in front of the camera is recognized as `Known` within `2.0 s` and ignored during patrol; an unenrolled person is classified `Unknown` and tracked smoothly.
- [ ] **Real X69 Flight Validation**: Loiley X69 takes off after two-step arming, holds stable hover-and-scan patrol, tilts camera and yaws/pitches smoothly to follow an unknown test subject indoors (with sticky target lock), and stops immediately on any manual stick input or E-Stop.
- [ ] **Operator Console & Observability**: SolidJS dashboard displays synchronized video + overlays, allows live PID tuning and patrol zone switching, enrolls/deletes known people, plays back recorded clips with synced overlay replay from `.mdat`/`.meta` + SQLite, and delivers webhook/Telegram notifications.
