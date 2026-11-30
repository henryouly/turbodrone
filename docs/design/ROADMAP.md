# Surveillance Drone Project — Phased Roadmap & Verification Plan

> **Related Documents:** [Goal](./GOAL.md) · [Tech Stack](./TECH_STACK.md) · [Simulation & Testing](./SIMULATION.md)

## Overview

This roadmap uses **`Phase X`** for major milestones and **`Phase X.Y`** for smaller, incremental, independently testable deliverables.

### Verification & Evidence Policy
- **Sub-phase gate (`Phase X.Y`):** Every sub-phase includes a targeted verification plan (unit/integration tests, protocol probes, or UI checks) that must pass before moving to the next sub-phase.
- **Milestone E2E gate (`Phase X`):** No major milestone is considered complete until its **End-to-End (E2E) Verification** passes and all **Required Evidence** artifacts are captured under `docs/evidence/phase-X/` (linked in a short `docs/evidence/phase-X/README.md` sign-off note).
- **Simulation & Test Strategy:** See [SIMULATION.md](./SIMULATION.md) for the 5-layer testing pyramid (`drone-sim` `sim:scene` / `sim:replay` / `sim:webcam`, wire-level `sim-x69-emu`, declarative scenarios, OVMS parity/soak tests, and the physical Loiley X69 safety ladder).

```mermaid
flowchart LR
    P1["Phase 1\nFoundation & Simulator"] --> P2["Phase 2\nX69 Hardware & Safety"]
    P2 --> P3["Phase 3\nPerson/Face & Monocular Depth"]
    P3 --> P4["Phase 4\nKnown People Recognition"]
    P4 --> P5["Phase 5\nOutdoor Patrol, Depth Shield & PID Follow"]
    P5 --> P6["Phase 6\nRecording"]
    P6 --> P7["Phase 7\nPlayback"]
    P7 --> P8["Phase 8\nAlert"]
    P8 --> P9["Phase 9\nIncident Log"]
    P9 --> P10["Phase 10\nOutdoor ArUco Waypoint Patrol"]
    P10 --> P11["Phase 11\nProduction Hardening"]
```

---

## Phase 1 — Foundation, Simulator & Operator Console Skeleton

**Milestone Goal:** Establish the `core/`, `server/`, and `web/` structure and ship an end-to-end offline simulator so all control, vision, and UI features can be built and tested without flying hardware.

### Phase 1.1 — Rust Workspace & Core Flight Traits (`core/`)
- [x] Initialize Cargo workspace under `core/` with `crates/drone-core`, `crates/drone-sim`, and `crates/server`.
- [x] Define `FlightTransport` and `VideoSource` traits, normalized stick model (`-1.0..+1.0`), speed tiers (`0..2`), and camera tilt state (`0=neutral, 1=down, 2=up`).
- [x] Add unit tests for stick scaling, deadzones, and axis clamping.
- **Verification:**
  - Run `cargo test --workspace` and `cargo clippy --workspace -- -D warnings`.
  - Verify edge cases in `drone-core`: NaN/out-of-range stick inputs clamp to `[-1.0, 1.0]`, deadzone zeroes small inputs, speed tiers scale roll/pitch only, and tilt state stays in `{0, 1, 2}`.

### Phase 1.2 — Virtual Drone Simulator (`core/crates/drone-sim`)
- [x] Implement a mock `VideoSource` reading from a local webcam or looped test MP4.
- [x] Implement `SimulatorTransport` simulating 2D/3D yaw, pitch, roll, hover altitude, and virtual camera tilt response.
- **Verification:**
  - Run `cargo test -p drone-sim`: feed a scripted sequence of takeoff → pitch forward → yaw right → tilt up → land and assert deterministic pose/heading/tilt updates.
  - Run a 10-second fixture MP4 playback test verifying monotonically increasing `frame_id` values and steady frame pacing without panics or leaks.

### Phase 1.3 — WebSocket Video & Control Hub (`core/crates/server`)
- [x] Stand up `axum` server with `/ws/video` (binary `[u64 frame_id][JPEG bytes]`, size-2 dropping queue per client), `/ws/telemetry` (JSON), and `/ws/control` (JSON).
- [x] Wire `turbojpeg` frame encoding and a deterministic control loop driving `SimulatorTransport`.
- **Verification:**
  - Run an automated Rust integration test (`cargo test -p server --test ws_hub`) connecting 2 concurrent WS clients:
    - Confirm binary `/ws/video` messages start with valid 8-byte big-endian `frame_id` followed by JPEG SOI (`0xFF 0xD8`) and EOI (`0xFF 0xD9`).
    - Stall client #2 and assert client #1 continues receiving fresh frames at full FPS (verifying per-client dropping queue isolation).
    - Send `/ws/control` axis payloads and assert `/ws/telemetry` reflects updated virtual drone state within `100 ms`.

### Phase 1.4 — SolidJS Operator Console Skeleton (`web/`)
- [x] Scaffold SolidJS + TypeScript + Vite + Tailwind + Kobalte app under `web/`.
- [x] Build `<canvas>` video player decoding `/ws/video` binary frames via `createImageBitmap` and tracking active `frame_id`.
- [x] Implement keyboard (`WASD`, Arrows, `PageUp`/`PageDown`, `Space` E-Stop) and Gamepad API input streaming at 30 Hz over `/ws/control`, plus live telemetry HUD.
- **Verification:**
  - Run `npm run typecheck`, `npm run build`, and component/unit tests (`vitest`) verifying binary frame header parsing (`DataView.getBigUint64`), keyboard-to-axes mapping, and `Space` E-Stop dispatch.
  - Run Playwright headless browser test against `core/` in simulator mode asserting `<canvas>` renders non-blank frames and HUD updates when keyboard events fire.

### Phase 1 E2E Verification & Required Evidence
- **E2E Scenario:** Launch `core/` in `drone-sim` mode with a test MP4 + `web/` in browser. Drive takeoff, pitch/roll/yaw via keyboard (and gamepad if attached), tilt camera (`PageUp`/`PageDown`), and trigger `Space` E-Stop.
- **Pass Thresholds:**
  - Sustained `25–30 FPS` rendered on `<canvas>` with `< 60 ms` local glass-to-glass latency.
  - Zero unhandled console errors or WS disconnects during a 60-second continuous control session.
  - E-Stop zeroes all virtual axes within `1` control tick (`<= 40 ms`).
- **Required Evidence (`docs/evidence/phase-1/`):**
  - `test_results.txt` — full output of `cargo test --workspace`, `vitest`, and Playwright E2E spec.
  - `sim_latency_fps.json` — 60-second telemetry/FPS/latency summary exported from `core/`.
  - `phase1_console_demo.mp4` (or screenshot set) — screen capture showing live `<canvas>` video, stick HUD responding to input, and E-Stop activation.

---

## Phase 2 — Loiley X69 (`x69_lg`) Hardware Integration & Safety Rails

**Milestone Goal:** Achieve reliable manual flight, camera tilt, and 720p HEVC RTSP video on the physical **Loiley X69** through `core/`, guarded by deterministic Rust safety watchdogs.

### Phase 2.1 — X69 UDP RC Transport (`core/crates/drone-x69`)
- [x] Implement `X69LgTransport` sending 28-byte wrapped packets (`ca 47 d5 00 14 00 00 00` + 20-byte `66 14 ... 99` XOR-checksummed payload) at 25 Hz to `172.16.11.1:23458`.
- [x] Add 1 Hz background `D1` keepalive (`ca 47 d1 00 00 00 00 00`), roll/pitch speed scaling (`0.55`, `0.75`, `1.0`), and momentary camera tilt (`byte 7`, `0x08`/`0x10`).
- [x] Port packet-format unit tests from [`test_x69_lg_protocol.py`](../../references/backend/tests/test_x69_lg_protocol.py) to Rust `#[test]`.
- **Verification:**
  - Run `cargo test -p drone-x69` verifying exact byte-for-byte parity with TurboDrone's Python `X69LgRcProtocolAdapter` (wrapper magic, LE length, XOR checksum, one-shot flag clearing, tilt bits, speed tiers).
  - Run a loopback UDP socket integration test measuring actual TX cadence over 5 seconds (`25 Hz ± 1 Hz` RC packets and `1 Hz ± 0.1 Hz` `D1` keepalives).

### Phase 2.2 — Live Hardware Flag Verification
- [ ] Capture and confirm `FLAG_TAKEOFF` (`0x01`), `FLAG_LAND` (`0x80`), `FLAG_EMERGENCY_STOP` (`0x02`), and tilt bits on real Loiley X69 hardware (resolving open items in [x69_lg.md](../research/x69_lg.md)).
- [ ] Document verified packet bytes and update `drone-x69` if firmware differs.
- **Verification:**
  - Capture stock app traffic and/or live bench test (props removed or tethered) with `tcpdump` / Wireshark on UDP `23458`.
  - Confirm each physical reaction (camera servo tilts up/down, takeoff spins motors, land descends, E-Stop immediately cuts motors) matches the exact bit sent.

### Phase 2.3 — 720p HEVC RTSP/TCP Ingest & On-Demand Decode (`core/crates/media` + `media-ffi`)
- [x] Integrate pure-Rust **`retina`** (`scottlamb/retina`) over RTSP/TCP to pull `rtsp://172.16.11.1/live/ch00_1` (H.265), wait for an IDR keyframe, extract VPS/SPS/PPS extradata, and broadcast raw HEVC packets via `tokio::sync::broadcast`.
- [x] Build a thin `media-ffi` crate wrapping minimal `libavcodec`/`libswscale` C APIs (SentryShot-style, no `ffmpeg` CLI) running in `spawn_blocking` (**Intel VA-API `vaapi`** hardware decode with software CPU fallback) + `turbojpeg` for `/ws/video` and clean auto-reconnect on stalls.
- **Verification:**
  - Run automated test against a local mock RTSP HEVC server (e.g., `mediamtx` + `ffmpeg` test source): verify decoded dimensions (`1280×720`), valid IDR-synced broadcast packets, valid JPEG output, and automatic recovery within `5 s` after killing and restarting the RTSP server mid-stream.
  - Bench-test against the live Loiley X69 RTSP endpoint for 3 continuous minutes checking frame rate stability and zero decoder memory growth.

### Phase 2.4 — Core Safety Watchdogs (`core/crates/drone-core`)
- [x] Implement instant `EStop` lockout (`Space` hotkey + red UI button) requiring explicit disarm/reset.
- [x] Add video-stall hover/reconnect/auto-land watchdog, max flight-time timer (default `5 min`, warning at 80%), and WebSocket-disconnect hover/land policy.
- **Verification:**
  - Deterministic unit/integration tests using `tokio::time::pause()` (simulated clock):
    - Assert `EStop` rejects subsequent autonomous/manual stick commands until explicit `Reset`.
    - Drop video feed → assert hover at `2.0 s` and `Landing` at `8.0 s`.
    - Advance flight timer → assert warning flag at 80% and `Landing` at 100%.
    - Close all WS clients → assert hover immediately and `Landing` after `10 s`.

### Phase 2 E2E Verification & Required Evidence
- **E2E Scenario:** Connect host to real **Loiley X69** Wi-Fi (`172.16.11.1`), launch `core/` + `web/`. Perform live manual flight (prop guards on, indoors): Takeoff → hover → pitch/roll/yaw maneuvers → camera tilt up/down → Land, plus a separate low-altitude E-Stop test and simulated Wi-Fi video-stall recovery test.
- **Pass Thresholds:**
  - Live 1280×720 video streams smoothly in `web/` with `< 200 ms` measured latency and zero corrupted HEVC smear frames.
  - All 4 axes + camera tilt + Takeoff/Land/E-Stop respond predictably on hardware.
  - Watchdog cleanly triggers hover/land on forced disconnect.
- **Required Evidence (`docs/evidence/phase-2/`):**
  - `x69_flags_verified.pcapng` + `flag_verification.md` — Wireshark capture and table confirming verified `takeoff`/`land`/`estop`/`tilt` bytes on real hardware.
  - `watchdog_test_results.txt` — `cargo test` output for `drone-x69`, `media`, and `drone-core` watchdogs.
  - `x69_manual_flight.mp4` — split or external phone video + `web/` screen capture proving manual flight, camera tilt, 720p stream, and E-Stop on physical X69.

---

## Phase 3 — Person, Face & Monocular Depth Perception (`server/` + `core/` + `web/`)

**Milestone Goal:** Stand up the decoupled Python/gRPC vision pipeline for real-time person detection (CPU YOLO for dev behind a pluggable `ModelBackend`), persistent multi-object tracking, face localization/alignment, and **monocular CV depth estimation** (for GPS-free / LiDAR-free outdoor obstacle avoidance), rendered as frame-synchronized overlays with inspection controls in `web/`.

### Phase 3.1 — Shared gRPC Contract & Latest-Frame Bridge
- [ ] Author `core/proto/vision.proto` (`AnalyzeFrame`, `Health`, plus `estimate_depth` / `DepthSummary` for 5-sector obstacle clearance, and extensibility fields for Phase 4 gallery RPCs and Phase 10 ArUco flags).
- [ ] Generate Rust `tonic` client (`core/crates/vision-client`) and Python `grpcio` stubs (`server/`).
- [ ] Implement overwrite-on-new latest-frame slot in `core/` (never queues stale frames) and `500 ms` ML heartbeat watchdog.
- **Verification:**
  - Run Rust + Python mock-server integration test: send 100 frames at 30 FPS while mock ML sleeps `80 ms` per RPC → assert queue depth never exceeds `1`, latest `frame_id` is always processed, and total lag stays bounded.
  - Kill mock ML process mid-stream → assert `core/` watchdog trips within `600 ms` and sets safe-hover flag.

### Phase 3.2 — Pluggable `ModelBackend`, CPU YOLO Person Detection & ByteTrack (`server/`)
- [ ] Set up `server/` Python package (`uv` + `pyproject.toml`) serving gRPC over Linux UDS (`/tmp/surveillance-ml.sock`).
- [ ] Define a pluggable `ModelBackend` interface (`ML_BACKEND=local_cpu` default for dev; `ML_BACKEND=ovms` wired in Phase 11.1 for prod).
- [ ] Implement `LocalCpuBackend` with Ultralytics **YOLO26n** (`yolo26n`, NMS-free, `classes=[0]`, configurable `imgsz=416`/`320`) + ByteTrack to emit normalized person bounding boxes with persistent `track_id` and detection confidence.
- **Verification:**
  - Run `pytest` on a labeled multi-person fixture video (2 people crossing paths + brief 0.5 s occlusion): assert person detection recall $\ge 90\%$, boxes normalized within `[0, 1]`, and `track_id` persistence across occlusion.
  - Benchmark CPU `AnalyzeFrame` p50/p95 latency on dev host (`< 50 ms` on CPU at `imgsz=416`/`320`).

### Phase 3.3 — Face Detection & Landmark Alignment on Tracked Persons (`server/`)
- [ ] Integrate InsightFace **SCRFD** face detector on upper-body/head crops of active person tracks.
- [ ] Return normalized face bounding box, 5-point landmarks, `face_visible` flag, and crop quality metrics (blur/size/pose score) attached to each `TrackedPerson`.
- **Verification:**
  - Run `pytest` on fixture clips with frontal faces, profile faces, and turned-away subjects: assert frontal face detection recall $\ge 95\%$, accurate `face_visible=false` when back is turned, and valid 5-point landmarks inside the head crop.

### Phase 3.4 — Monocular CV Depth Estimation & 5-Sector Obstacle Clearance (`server/`)
- [ ] Integrate **YOLO26n-depth** (`yolo26n-depth`, metric meters @ `384×384` default / `320×320` fast mode via `ultralytics`/`onnxruntime` CPU behind `ModelBackend`, with Depth Anything V2 Small as an optional Apache-2.0 fallback and configurable frame stride for dev CPU budgets).
- [ ] Implement sky/ground ROI masking, near-quantile aggregation across 5 horizontal forward sectors (`left`, `center_left`, `center`, `center_right`, `right`), temporal EMA smoothing, and low-confidence detection (sun washout / blur) to emit `DepthSummary` (`sector_clearance_m`, `min_center_clearance_m`, `suggested_avoid_yaw`, `ObstacleAlert`, `confidence`).
- **Verification:**
  - Run `pytest` on outdoor obstacle-approach fixture clips (tree/pillar/wall dead-ahead, obstacle left with open right, clear yard): assert monotonic decrease in `min_center_clearance_m` on approach, `BLOCKED` alert fires before threshold, `suggested_avoid_yaw` points toward the open sector $\ge 90\%$ of frames, and washed-out/blank frames drop `confidence` to trigger `OBSTACLE_UNKNOWN`.
  - Benchmark CPU depth latency and confirm combined YOLO + depth pipeline stays within the `500 ms` watchdog budget on dev CPU (with OVMS acceleration in Phase 11.1).

### Phase 3.5 — Frame-Synchronized Overlays, Depth HUD, Capabilities & Inspection UX (`core/` + `web/`)
- [ ] Expose `GET /api/capabilities` (backend-supported controls across `drone-sim` and `drone-x69`) and `POST /api/capture/photo` (zero-reencode snapshot from `core/`'s latest JPEG buffer).
- [ ] Pair `/ws/telemetry` person/face detections and `DepthSummary` with the painted `/ws/video` `frame_id`.
- [ ] Render `<svg>` person bounding boxes, nested face bounding boxes, `track_id`, confidence, **5-sector depth clearance bar** (green/amber/red), and live ML FPS / p95 latency readout.
- [ ] Wrap `<canvas>` + `<svg>` in a shared **`1×–4×` digital zoom & drag-pan viewport** (keeping overlays pixel-locked while inspecting distant outdoor subjects) and add a floating instant-snapshot shutter button.
- **Verification:**
  - Run `vitest` verifying frame-ID buffer matching, stale-overlay fallback, depth-bar alert mapping, and zoom/pan coordinate math.
  - Run Playwright test verifying person/face `<svg>` boxes and 5-sector depth HUD render accurately, `1×–4×` zoom transforms both `<canvas>` and `<svg>` together, and clicking the shutter button hits `POST /api/capture/photo` and saves a valid JPEG.

### Phase 3 E2E Verification & Required Evidence
- **E2E Scenario:** Run all three processes (`core/` + `server/` + `web/`) with the real **Loiley X69** camera outdoors (stationary/hand-held, props off). Have 2 testers walk across the 720p RTSP feed, cross paths, turn away/back, walk toward a yard tree/fence (verifying live depth sector clearance shifts `CLEAR → CAUTION → BLOCKED` and suggests the open side), snap a photo via `web/`, and kill/restart `server/` mid-run to verify ML watchdog recovery.
- **Pass Thresholds:**
  - End-to-end throughput $\ge 15\text{ FPS}$ (dev CPU strided depth acceptable; full-rate under Phase 11 OVMS) with ML inference staying well inside the `500 ms` watchdog.
  - Both testers retain stable `track_id` values across brief occlusions; nested face boxes appear cleanly whenever facing the camera and clear cleanly when turned away.
  - Depth HUD accurately flags `BLOCKED` on close outdoor obstacles and recommends the open horizontal sector.
  - Killing `server/` trips the `500 ms` ML-disconnected warning in `web/` without crashing `core/`.
- **Required Evidence (`docs/evidence/phase-3/`):**
  - `detection_tracking_depth_eval.json` — pytest person recall, face recall, track-ID stability, depth obstacle-approach/sector accuracy, and p50/p95 inference latency metrics.
  - `phase3_detection_demo.mp4` — `web/` screen recording showing synchronized person + face boxes, 5-sector depth clearance bar, `1×–4×` zoom/pan, and instant snapshot capture on the live X69 RTSP feed.
  - `watchdog_fault_log.txt` — `core/` structured log proving clean `500 ms` ML-timeout detection and recovery on `server/` restart.

---

## Phase 4 — Known People Recognition & Gallery (`server/` + `core/crates/storage` + `web/`)

**Milestone Goal:** Layer face recognition, a persistent SQLite Known-People gallery, and track-level `Pending`/`Known`/`Unknown` identity classification onto the Phase 3 tracking pipeline.

### Phase 4.1 — Face Embedding Extraction & Cosine Gallery Matcher (`server/`)
- [ ] Integrate InsightFace **ArcFace** (`buffalo_sc` / `w600k_mbf`) on aligned Phase 3.3 face crops to extract 512-D L2-normalized embeddings.
- [ ] Implement an in-memory NumPy gallery index computing cosine similarity against enrolled embeddings, exposed via gRPC `EnrollPerson`, `DeletePerson`, and `ReloadGallery`.
- **Verification:**
  - Run `pytest` on a curated verification set (same-person pairs across lighting/angles vs impostor pairs): assert true-accept rate $\ge 95\%$ and false-accept rate $\le 1\%$ at default threshold $\tau_{\text{match}}$, and gallery lookup time `< 1 ms`.

### Phase 4.2 — Per-Track Identity State Machine (`server/`)
- [ ] Implement track-level identity state transitions keyed by ByteTrack `track_id`:
  - `Pending` → `Known(person_id, name)` once similarity $\ge \tau_{\text{match}}$ across $K$ frames (sticky for the lifetime of `track_id`, even when the person turns away).
  - `Pending` → `Unknown` when visible faces fail match for $M$ frames **or** `Pending` exceeds `T_verify` (`3.0 s`) without a known match.
- [ ] Skip redundant ArcFace inference on tracks already locked as `Known` (only re-checking periodically if configured), keeping recognition overhead minimal.
- **Verification:**
  - Run `pytest` identity suite against 3 fixture clips:
    1. Enrolled person facing camera → transitions `Pending → Known(name)` within `2.0 s` and remains `Known` after turning their back to camera.
    2. Unenrolled person facing camera → transitions `Pending → Unknown` after $M$ mismatched frames.
    3. Unenrolled person with back turned the whole time → stays `Pending`, then promotes to `Unknown` after `T_verify` (`3.0 s`).

### Phase 4.3 — SQLite Known-People Storage & Gallery Sync (`core/crates/storage` + `core/crates/server`)
- [ ] Add `sqlx` SQLite migrations for `known_people` and `face_embeddings` tables plus REST endpoints (`GET/POST/DELETE /api/people`, `POST /api/people/:id/photos`).
- [ ] Wire enrollment/deletion endpoints to extract embeddings via `server/` gRPC (`EnrollPerson`), persist embeddings + source images locally, and trigger `ReloadGallery` automatically on startup and after every mutation.
- **Verification:**
  - Run `cargo test -p storage -- people`: verify CRUD migrations, cascading deletes of embeddings, and WAL concurrency.
  - Run integration test: enroll a person via REST, restart both `core/` and `server/`, and assert `server/` reloads the persisted embedding automatically without manual intervention.

### Phase 4.4 — SolidJS Known-People Enrollment UI & Identity Overlays (`web/`)
- [ ] Build the **Known People** page in `web/` to add/delete people, upload multiple reference photos per person, or capture a live face snapshot directly from the active drone feed (reusing Phase 3.5's zero-reencode `POST /api/capture/photo`).
- [ ] Upgrade Phase 3.5 `<svg>` overlays to color-code tracks by identity state (`Known` green with name + match score, `Pending` amber with countdown, `Unknown` red).
- **Verification:**
  - Run Playwright E2E test: enroll a person via photo upload and live snapshot in `web/`, verify gallery list updates, and assert green (`Known`), amber (`Pending`), and red (`Unknown`) overlays render accurately from telemetry.

### Phase 4 E2E Verification & Required Evidence
- **E2E Scenario:** Run `core/` + `server/` + `web/` with the live **Loiley X69** camera (stationary/hand-held). Enroll Tester A via the `web/` Known People page (live snapshot capture), then have Tester A (known) and Tester B (unknown) walk through the 720p RTSP feed together, turn around, and exit/re-enter. Delete Tester A from `web/` and confirm they immediately classify as `Unknown` on next appearance.
- **Pass Thresholds:**
  - End-to-end throughput remains $\ge 15\text{ FPS}$ with recognition enabled (ML inference p95 $< 65\text{ ms}$).
  - Tester A classified `Known(Tester A)` within `2.0 s` with zero false `Unknown` flips while tracked; Tester B classified `Unknown` within `3.0 s`.
  - Removing Tester A propagates via `ReloadGallery` within `1.0 s`.
- **Required Evidence (`docs/evidence/phase-4/`):**
  - `recognition_eval_report.json` — pytest TAR/FAR metrics, identity state-machine test results, and p50/p95 latency with ArcFace active.
  - `phase4_known_people_demo.mp4` — `web/` screen recording showing live enrollment of Tester A, simultaneous green (`Known`) and red (`Unknown`) overlays, back-turned sticky `Known` persistence, and deletion → `Unknown` reclassification.
  - `gallery_persistence_log.txt` — log proving clean gallery reload across `core/` + `server/` restart.

---

## Phase 5 — Autonomous Outdoor Patrol, Depth Obstacle Avoidance & PID Follow

**Milestone Goal:** Close the autonomous outdoor control loop in `core/`: calibrate gyro on the ground, take off into declarative patrol (hover-and-scan or depth-guarded perimeter loops), avoid yard obstacles using monocular CV depth without GPS/LiDAR, verify detected people using Phase 4 identity states, and smoothly follow `Unknown` targets using depth-guarded PID yaw/pitch + motorized camera tilt.

### Phase 5.1 — Surveillance FSM, Two-Step Arming & Ground-Only Calibration (`core/crates/drone-core` + `web/`)
- [ ] Implement FSM transitions: `Idle → Armed → Takeoff → Patrol ↔ AvoidObstacle / Investigate → Follow ↔ AvoidObstacle / SearchLost → Patrol / Landing / Manual / EStop`.
- [ ] Enforce two-step arming in both `core/` and `web/`: autonomous takeoff requires explicit **"Arm & Start Patrol"** confirmation (rejecting un-armed takeoff commands).
- [ ] Enforce ground-only **Pre-Patrol Gyro Calibration** (`FLAG_CALIBRATE`, `0x04`): allowed only in `Idle` (rejected whenever airborne or `EStopLocked`), surfaced in `web/` based on `GET /api/capabilities`.
- [ ] Add unit and simulation tests covering every legal transition and timeout path.
- **Verification:**
  - Run `cargo test -p drone-core -- fsm`: exhaustive state-transition matrix tests asserting valid transitions, rejection of un-armed takeoff, airborne gyro-calibrate rejection, illegal transition blocks (`EStop → Patrol` blocked until `Reset`), and deterministic timer expirations (`Takeoff` warmup, `T_avoid`, `T_verify`, `T_lost`, `T_search`).

### Phase 5.2 — Declarative `PatrolStep` Patrol Engine & Multi-Zone Presets (`core/crates/drone-core` + `storage`)
- [ ] Implement post-takeoff optical-flow hover warmup timer before autonomous movement starts.
- [ ] Build a synchronous 25 Hz declarative `PatrolStep` engine (`Hold { axes, tilt, duration }`, `YawSweep`, `TiltStep`, `Dwell`) driven by monotonic `tokio::time::Instant` (zero background sleep threads, 1-tick `<= 40 ms` preemption) persisted in SQLite (`patrol_zones.steps_json`):
  - **360° Yard / Area Sweep**: Hover-in-place slow yaw rotation + periodic camera tilt steps + brief `Dwell` pauses for crisp face capture.
  - **Sector / Driveway / Gate Sentry**: Oscillating yaw arc + tilt scan + `Dwell` pauses.
  - **Depth-Guarded Perimeter Loop (`Circle` / `Square` / Custom Legs)**: Bounded (`<= 0.25–0.35`) forward/yaw perimeter sequences that **require active monocular depth avoidance** and explicit clear-perimeter confirmation.
- **Verification:**
  - Run simulation test (`cargo test -p drone-core -- patrol`): verify `360° Sweep`, `Sector Sentry`, and `Circle`/`Square` leg sequences step deterministically under `tokio::time::pause()`, respect output caps, reject open-loop perimeter start if depth estimation is disabled/unhealthy, and preempt in `<= 1` tick on person detection or manual input.

### Phase 5.3 — Monocular Depth Obstacle Shield & `AvoidObstacle` Reflex (`core/crates/drone-core`)
- [ ] Implement `ObstacleShield` wrapping autonomous forward motion (`Patrol`, `Follow`, Phase 10 `ArUco`) using Phase 3.4's 5-sector `DepthSummary`:
  - **`CAUTION` (`< 2.5 m`)**: Proportionally scale down forward `pitch` and apply a gentle yaw bias toward the clearest horizontal sector.
  - **`BLOCKED` (`< 1.3 m`, sustained $N$ frames)**: Immediately clamp forward `pitch <= 0.0` (tiny bounded retreat `<= 0.15` only if `< 0.8 m`), transition to `AvoidObstacle`, and yaw in place toward the widest open sector (`left` vs. `right`, with hysteresis) until center clearance recovers `> 2.2 m` for a settle window, then resume the prior state.
  - **Trapped Timeout (`T_avoid`, default `6.0 s`)**: Hold safe hover, raise operator alert, and auto-land if unattended.
  - **Depth-Stale / Low-Confidence & Blind-Spot Guards**: Clamp forward pitch to `0.0` whenever depth telemetry is stale (`> 500 ms`) or `OBSTACLE_UNKNOWN`, and aggressively cap forward pitch when `camera_tilt` is pitched sharply downward.
- **Verification:**
  - Run closed-loop virtual-obstacle tests (`cargo test -p drone-core -- obstacle`):
    - Drone flying a `Square`/`Circle` perimeter toward a tree/pillar slows smoothly in `CAUTION`, stops with `pitch <= 0.0` in `BLOCKED`, yaws toward the open side without left-right thrashing, and resumes patrol with zero collisions.
    - Surrounded dead-end triggers safe hover/land at `T_avoid`.
    - Stale depth (`> 500 ms`) or `OBSTACLE_UNKNOWN` immediately clamps forward pitch to `0.0`.

### Phase 5.4 — Depth-Guarded PID Yaw, Pitch, Camera Tilt & Sticky Multi-Target Lock
- [ ] Implement pure-Rust PID controllers for yaw (horizontal centering) and pitch (box-width standoff maintenance + bounded retreat when too close), plus momentary tilt pulse logic for vertical centering.
- [ ] Pipe `Follow` pitch/yaw outputs through the Phase 5.3 **Depth Obstacle Shield** so the drone never collides with a tree, fence, or parked car while pursuing an `Unknown` person.
- [ ] Add derivative low-pass filter, integral anti-windup, configurable deadzones, autonomous output clamps ($\le 35\%$), and slew-rate limiting.
- [ ] Implement **sticky target lock** on the active `Unknown` `track_id` (ignoring additional unknown people entering frame until the locked target is lost) plus a `select_target(track_id)` control command so the operator can click any bounding box in `web/` to switch targets (working cleanly alongside `1×–4×` zoom/pan).
- **Verification:**
  - Run closed-loop step-response and multi-target unit tests in `drone-core`:
    - Offset target (`x=0.85`, `width=0.15`) converges within deadzone without overshoot $> 15\%$ and never violates output clamp ($\le 0.35$) or slew-rate limit.
    - Close target (`width=0.90`) produces bounded negative pitch (retreat).
    - Tree/pillar placed between drone and `Unknown` target causes Depth Shield to brake/steer around obstacle before resuming pursuit.
    - High/low target (`y=0.15` / `y=0.80`) emits bounded momentary tilt pulses (`0x08` / `0x10`) and returns to neutral inside deadzone.
    - Introduce a closer second `Unknown` track while following `track_id=1` → assert lock stays on `track_id=1` until explicit `select_target(2)` switches immediately to `track_id=2`.

### Phase 5.5 — Target Loss Recovery, Backend Manual Supremacy & Manual-Only Flight Feel
- [ ] Implement `SearchLost` behavior: immediately zero pitch/roll on target loss and yaw-scan in the last known direction for `T_search` seconds before resuming `Patrol`.
- [ ] Enforce strict **backend-side** manual override in `core/`: any non-zero stick input immediately drops out of `Takeoff`/`Patrol`/`AvoidObstacle`/`Investigate`/`Follow`/`SearchLost` into `Manual` (never relying on the browser to cancel autonomy).
- [ ] Add **Manual Flight Feel Profiles** (`Precise` / `Normal` / `Aggressive` expo curves) applied **exclusively to manual stick inputs** for smooth outdoor/indoor takeover; strictly bypass manual expo in all autonomous modes.
- **Verification:**
  - Run `drone-sim` integration tests:
    - Drop target from ML detections while in `Follow` → assert pitch/roll drop to `0.0` within 1 tick, `SearchLost` scans in last horizontal error direction, re-locks if target returns, or returns to `Patrol` after `T_search`.
    - Inject a `0.05` stick command during `Takeoff`, `Patrol`, `AvoidObstacle`, `Investigate`, `Follow`, and `SearchLost` → assert immediate transition to `Manual` in every state.
    - Switch manual feel to `Precise` and assert manual sticks apply gentle expo while autonomous PID outputs remain identical and linear.

### Phase 5.6 — Live Tuning UI & Supervised Outdoor Flight Validation (`web/` + X69)
- [ ] Build live PID sliders, depth obstacle-shield threshold inputs (`d_caution`, `d_stop`, `d_clear`), manual `Flight Feel` selector (`Precise`/`Normal`/`Aggressive`), ground-only **Calibrate Gyro** button, click-to-switch target bounding boxes, two-step arm confirmation modal, and patrol zone selector (`360° Sweep`, `Sector Sentry`, depth-guarded `Circle`/`Square`) in `web/` backed by SQLite `pid_profiles` and `patrol_zones`.
- [ ] Validate full `Idle → Calibrate → Arm → Takeoff → Patrol → AvoidObstacle → Investigate → Follow → SearchLost → Patrol` loop first in `sim:scene` (outdoor yard with virtual trees/fences + `x69_outdoor_breeze` wind profile), then outdoors on the Loiley X69 in calm wind (`< 3 m/s`, prop guards on).
- **Verification:**
  - UI + REST test: adjust PID gains, depth thresholds, flight feel, and active patrol zone in `web/`, verify hot-reload in `core/` telemetry immediately without restarting flight, and confirm persistence across server restart.
  - Complete simulated full-mission dry run (including obstacle avoidance under `x69_outdoor_breeze`) before any real X69 autonomous flight.

### Phase 5 E2E Verification & Required Evidence
- **E2E Scenario:** Run two full autonomous missions — **(A) Outdoor Yard `sim:scene` E2E** and **(B) Real Supervised Outdoor Loiley X69 Flight (calm wind `< 3 m/s`, prop guards on, clear yard with soft/safe test obstacle)**:
  1. Run ground-only **Calibrate Gyro**, complete two-step **Arm & Start Patrol** confirmation in `web/` → drone takes off, stabilizes, and begins patrol (hover-and-scan or depth-guarded perimeter leg).
  2. Drone approaches a yard obstacle (virtual tree/pillar in sim; safe foam/cardboard obstacle outdoors) → Depth Shield transitions `CLEAR → CAUTION → BLOCKED` (`AvoidObstacle`), brakes forward pitch to `0`, yaws cleanly toward the open sector, and resumes `Patrol`.
  3. Enrolled `Known` person walks into frame → drone enters `Investigate`, identifies `Known`, and resumes `Patrol`.
  4. Unenrolled `Unknown` person enters frame and walks slowly left/right/back → drone enters `Follow`, smoothly yaws/pitches/tilts to keep them centered at standoff distance while respecting depth clearance (and holds sticky lock if a second person crosses frame).
  5. `Unknown` person steps behind cover → drone enters `SearchLost`, hovers and scans, then returns to `Patrol` after timeout.
  6. Operator touches manual stick (`Precise` feel) → drone immediately switches to `Manual` and lands safely.
- **Pass Thresholds:**
  - All state transitions occur in expected order with zero obstacle collisions, zero oscillations, and zero unsafe pitch spikes (all autonomous axes $\le 35\%$).
  - Manual override latency `< 80 ms` from browser keypress to `Manual` state in `core/`.
- **Required Evidence (`docs/evidence/phase-5/`):**
  - `fsm_pid_depth_test_results.txt` — `cargo test` output for FSM, two-step arming, ground-only calibration, declarative `PatrolStep` engine, `ObstacleShield` / `AvoidObstacle`, PID step response, sticky lock, manual-only flight feel, and manual override tests.
  - `flight_telemetry_trace.csv` (or `.json`) — timestamped log of `fsm_state`, 5-sector `depth` clearances, target `(x, y, width)`, and commanded `(yaw, pitch, tilt)` across the full mission proving smooth avoidance and PID convergence.
  - `phase5_autonomous_flight.mp4` — synchronized external yard video + `web/` screen capture showing the complete Calibrate → Arm/Takeoff → Patrol → AvoidObstacle → Known ignore → Unknown follow → SearchLost → Manual override sequence.

---

## Phase 6 — Recording (SentryShot-Style Crash-Safe `.mdat`/`.meta`)

**Milestone Goal:** Capture crash-safe, zero-transcode raw HEVC video evidence with `5 s` IDR-aligned pre-event context and JPEG thumbnails whenever an `Unknown` person is confirmed (or toggled manually from `web/`), with near-zero CPU overhead on the 25 Hz flight loop.

### Phase 6.1 — Compressed HEVC IDR-Aligned Pre-Event Ring Buffer (`core/crates/media`)
- [ ] Subscribe to `retina`'s raw compressed HEVC broadcast channel and maintain a bounded circular buffer continuously holding at least `5 s` of raw HEVC samples anchored at the oldest IDR keyframe (with a hard RAM ceiling).
- [ ] Ensure ring-buffer ingestion is completely non-blocking and performs zero re-encoding.
- **Verification:**
  - Run `cargo test -p media -- ring_buffer`: feed 60 seconds of synthetic HEVC GOPs at 30 FPS and assert the flushed pre-roll always starts on an IDR keyframe (`random_access_present`), spans `>= 5.0 s`, and keeps RAM strictly bounded.

### Phase 6.2 — Crash-Safe `.mdat`/`.meta` Writer, Post-Roll Merge, Manual `REC` & Thumbnail Capture (`core/crates/media` + `core/crates/server`)
- [ ] Build an async recording state machine (`Idle → Recording → PostRoll → Closed`) triggered on FSM entry into `Follow` (`Unknown` confirmed) **or** manual `POST /api/recording/start` & `POST /api/recording/stop` endpoints (zero-transcode raw HEVC — avoiding blocking MJPEG-AVI re-encoding on the video pump thread).
- [ ] Write raw HEVC payload bytes continuously to `data/clips/<clip_id>.mdat` and append fixed 25-byte sample records (`flags`, `pts`, `dts_offset`, `duration`, `offset`, `size`) plus header/extradata to `data/clips/<clip_id>.meta` (modeled on SentryShot's crash-safe format).
- [ ] Merge back-to-back triggers occurring during the `3 s` `PostRoll` into the same active recording rather than fragmenting short clips.
- [ ] Capture a best-frame JPEG snapshot thumbnail (`data/clips/<clip_id>.jpg`, preferring the highest-confidence/largest bounding-box frame).
- **Verification:**
  - Integration test feeding synthetic HEVC GOPs (`t=0..25 s`), triggering `Follow` at `t=10 s`, ending at `t=15 s`:
    - Assert `.meta` header + 25-byte sample records parse cleanly, start on an IDR keyframe around `t<=5 s`, end around `t=18 s`, and every sample's `(offset, size)` maps within `.mdat`.
  - Re-trigger `Follow` at `t=16.5 s` (inside post-roll) → assert a single continuous `.mdat`/`.meta` recording is produced.
  - Trigger manual `POST /api/recording/start` → `stop` → assert valid `.mdat`/`.meta` clip without affecting 25 Hz RC cadence.

### Phase 6.3 — Crash Resilience, Disk Quota & Floating Capture Controls (`core/crates/media` + `web/`)
- [ ] Verify partial `.mdat`/`.meta` recordings remain readable up to the last flushed sample even if `core/` is killed with `SIGKILL` or hits `EStop` mid-recording (truncate any incomplete trailing `< 25` byte `.meta` record on read).
- [ ] Add configurable clip storage quota (max GB or max retention days) with automatic FIFO eviction of oldest `.mdat`/`.meta`/`.jpg` sets.
- [ ] Broadcast `recording: { active, clip_id, duration_s }` in `/ws/telemetry` and render floating `CaptureControls` (pulsing manual `REC` toggle + instant shutter snapshot button) in `web/`.
- **Verification:**
  - Integration tests: simulate abrupt truncation / `SIGKILL` mid-recording → assert reader cleanly recovers all prior complete frames; fill temp clips directory past quota → assert oldest `.mdat`/`.meta`/`.jpg` sets are evicted cleanly.

### Phase 6 E2E Verification & Required Evidence
- **E2E Scenario:** Run `core/` + `server/` + `web/` (simulator or Loiley X69) with `CaptureControls` and `REC` indicator visible. Test manual `REC` start/stop + instant photo snapshot, then have an `Unknown` person enter frame at `t=10 s`, remain for `5 s`, step away for `1.5 s` (re-entering during post-roll), and leave cleanly. In a second run, send `SIGKILL` mid-recording and verify the partial recording remains readable.
- **Pass Thresholds:**
  - `.mdat`/`.meta` captures the full IDR-aligned `5 s` pre-roll, continuous merged event, and `3 s` post-roll with zero encoding CPU spike.
  - High-res JPEG thumbnail clearly shows the `Unknown` subject.
  - 25 Hz RC loop jitter stays `< 5 ms` throughout pre-buffer flush and continuous disk writes; `SIGKILL` partial recording still yields playable frames.
- **Required Evidence (`docs/evidence/phase-6/`):**
  - `recording_test_results.txt` — `cargo test -p media` output (IDR ring buffer, `.mdat`/`.meta` parser, post-roll merge, manual `REC` toggle, quota eviction, `SIGKILL` truncation recovery).
  - `sample_clip.mdat` + `sample_clip.meta` + `sample_clip.jpg` + `clip_inspect.txt` — actual recorded clip set, thumbnail, and sample-index summary proving IDR pre-roll and duration.
  - `rc_jitter_during_rec.json` — RC tick timing stats proving `< 5 ms` jitter while recording.

---

## Phase 7 — Playback

**Milestone Goal:** Serve crash-safe `.mdat`/`.meta` recordings as smooth, scrubbable in-browser video in `web/` with synchronized bounding-box, identity, and FSM state overlay replay.

### Phase 7.1 — On-The-Fly fMP4 Muxer & HTTP Range API (`core/crates/media` + `core/crates/server`)
- [ ] Build a pure-Rust fragmented MP4 (`ftyp`/`moov`/`moof`/`mdat`) muxer reading `.mdat`/`.meta` with sublinear binary-search time-range seeking on `.meta` sample indices (SentryShot-style).
- [ ] Expose `GET /api/clips/:id/video` with RFC 7233 `Range` support (`206 Partial Content`, `Accept-Ranges: bytes`, `Content-Range`), plus an optional `?codec=h264` query fallback using `media-ffi` (`h264_vaapi` / `libx264 ultrafast`) for Linux browsers that lack native HEVC `<video>` decoding.
- [ ] Expose `GET /api/clips/:id/thumbnail` and `GET /api/clips/:id/download` (muxed `.mp4` attachment) with strict clip-ID validation to prevent path traversal.
- **Verification:**
  - Run `cargo test -p media -- mp4_muxer` + `ffprobe` on muxed output asserting valid playable MP4 (`hevc` native and `h264` fallback).
  - Run `cargo test -p server -- clips_api`: assert `Range: bytes=0-1023` returns `206 Partial Content` with valid `Content-Range`, and traversal IDs (`../secret`) return `400`/`404`.

### Phase 7.2 — Recorded Detection, Depth & FSM Timeline Sidecar (`core/crates/media` + `core/crates/server`)
- [ ] Write a lightweight frame-aligned sidecar (`data/clips/<clip_id>.events.jsonl`) during recording capturing clip-relative timestamp (`offset_ms`), `fsm_state`, `active_target_track_id`, 5-sector `depth` alert/clearance summary, and `persons[]` bounding boxes/identities.
- [ ] Expose `GET /api/clips/:id/events` returning the parsed timeline for synchronized replay.
- **Verification:**
  - Automated integration test verifying `.events.jsonl` offsets stay aligned within `±50 ms` of `.meta` sample PTS timestamps across pre-roll, follow, and post-roll, and `GET /api/clips/:id/events` returns valid JSON.

### Phase 7.3 — SolidJS Clip Player & Synchronized Overlay Replay (`web/`)
- [ ] Build a reusable `ClipPlayer` component in `web/`: auto-detect browser HEVC capability (`video.canPlayType('video/mp4; codecs="hvc1.1.6.L93.B0"')`) to choose native HEVC vs `?codec=h264` automatically, with Play/Pause, `-1/+1` frame-step buttons, playback speed (`0.5x` / `1x` / `2x`), and `.mp4` download button.
- [ ] Render timeline scrubber markers showing `AvoidObstacle`, `Investigate`, `Follow`, and `SearchLost` segments.
- [ ] Synchronize an `<svg>` overlay layer to `video.currentTime` (via `requestVideoFrameCallback` or `requestAnimationFrame`) to replay bounding boxes, track IDs, `Known`/`Unknown` badges, and depth-clearance alert state, with an "Overlays On/Off" toggle.
- **Verification:**
  - Run `vitest` testing codec capability detection, binary search lookup of sidecar events by `currentTime`, and segment marker calculation.
  - Run Playwright E2E test loading a Phase 6 `.mdat`/`.meta` clip in `ClipPlayer`: assert `<video>` reaches `readyState >= 2`, scrubbing triggers a `206` range request, and the `<svg>` bounding box updates to match the frame's sidecar entry.

### Phase 7 E2E Verification & Required Evidence
- **E2E Scenario:** Open a Phase 6 `.mdat`/`.meta` recording inside the `web/` `ClipPlayer` on Linux Chrome/Firefox, play at `1x` and `0.5x`, scrub backward into the `5 s` pre-roll and forward into the `Follow` segment, toggle overlays off/on, step frame-by-frame, and download the muxed `.mp4`.
- **Pass Thresholds:**
  - Playback starts in `< 300 ms` and scrubbing seeks in `< 200 ms` via HTTP `206 Partial Content`.
  - Replayed `<svg>` bounding boxes visually track the person within `±1` frame across speed changes and scrubs.
- **Required Evidence (`docs/evidence/phase-7/`):**
  - `playback_test_results.txt` — `cargo test`, `ffprobe` validation on muxed MP4, `vitest`, and Playwright playback test output (including HTTP `206` assertion).
  - `phase7_playback_demo.mp4` — screen capture showing timeline scrubbing, speed toggle, state-segment markers, and synced `<svg>` overlay replay on a real recorded clip.

---

## Phase 8 — Alert

**Milestone Goal:** Deliver timely, spam-free external notifications with incident snapshots whenever an `Unknown` person or critical safety fault occurs, configurable directly from `web/`.

### Phase 8.1 — Alert Event Bus, Deduplication & Cooldown Engine (`core/crates/server/src/alerts/`)
- [ ] Decouple alert emission from the FSM/watchdogs via a bounded async `tokio::sync::mpsc` event bus so network calls never block flight control.
- [ ] Support typed alert triggers: `UnknownFollowStarted`, `ObstacleAvoidTrapped`, `WatchdogMlTimeout`, `WatchdogVideoStall`, and `FlightTimerWarning`.
- [ ] Implement per-channel cooldown windows (`cooldown_s`) and per-track deduplication (avoid repeat alerts when the same `track_id` flickers or re-locks during a single encounter).
- **Verification:**
  - Run `cargo test -p server -- alerts::engine`: fire 5 rapid `UnknownFollowStarted` events for the same `track_id` and 3 events within `cooldown_s` → assert exactly 1 dispatch passes; advance simulated clock past cooldown for a new `track_id` → assert dispatch fires.

### Phase 8.2 — Notification Channels: Generic Webhook & Telegram Bot (`core/crates/server/src/alerts/`)
- [ ] Implement a `NotificationChannel` trait with two async `reqwest` (`rustls-tls`) adapters:
  - **Generic JSON Webhook** (Discord / Slack / Home Assistant compatible payload with optional HMAC signature header and snapshot URL/base64 option).
  - **Telegram Bot API** (`sendPhoto` multipart upload attaching the Phase 6 JPEG snapshot + caption with timestamp, mode, and track summary).
- [ ] Add bounded exponential-backoff retries (e.g., 3 attempts with `5 s` timeout) and persist final delivery result (`sent` / `failed` + error message).
- **Verification:**
  - Run `wiremock` integration tests:
    - Assert exact Webhook JSON schema + headers and valid Telegram multipart JPEG upload.
    - Inject HTTP `500` twice then `200` → assert retry succeeds on attempt 3.
    - Inject permanent timeout → assert graceful failure logging with zero impact on 25 Hz RC loop cadence.

### Phase 8.3 — Alert Channel Persistence & Settings UI (`core/crates/storage` + `web/`)
- [ ] Add `sqlx` migration for `alert_channels` and `alert_deliveries` tables, with secret tokens/URLs masked on `GET /api/alerts/channels`.
- [ ] Build the **Alert Settings** page in `web/` to create/edit/enable/disable Webhook and Telegram channels, select subscribed trigger types, set cooldowns, and click **"Send Test Alert"** with live pass/fail feedback.
- **Verification:**
  - Run `cargo test -p storage -- alerts` verifying secret masking and CRUD persistence.
  - Run Playwright test creating a Webhook channel in `web/`, clicking **"Send Test Alert"** against a mock receiver, and asserting green delivery confirmation toast in UI.

### Phase 8 E2E Verification & Required Evidence
- **E2E Scenario:** Configure a real Webhook endpoint (or Telegram test bot) via `web/` Alert Settings, verify **"Send Test Alert"**, then trigger an autonomous `Unknown` follow event (followed by a second trigger inside the cooldown window and a simulated unreachable channel test).
- **Pass Thresholds:**
  - Real external alert with attached snapshot arrives within `3.0 s` of `Unknown` confirmation.
  - Duplicate event within `cooldown_s` is suppressed (logged as deduplicated/cooled-down).
  - Unreachable channel logs failed delivery without stalling flight loop or video streaming.
- **Required Evidence (`docs/evidence/phase-8/`):**
  - `alert_test_results.txt` — `cargo test` (`engine`, `wiremock`, `storage`) + Playwright Settings UI test log.
  - `alert_delivery_proof.png` — screenshot of the delivered Telegram/Webhook message showing the captured JPEG snapshot and metadata.
  - `cooldown_and_retry_log.txt` — structured server log demonstrating cooldown suppression and retry handling.

---

## Phase 9 — Incident Log

**Milestone Goal:** Unify Recording (Phase 6), Playback (Phase 7), and Alerts (Phase 8) into an auditable SQLite incident management and triage workspace in `web/`.

### Phase 9.1 — Incident Lifecycle & SQLite Schema (`core/crates/storage`)
- [ ] Add `sqlx` migrations for `incidents` (`id`, `started_at`, `ended_at`, `track_id`, `duration_s`, `clip_id`, `snapshot_path`, `disposition`, `notes`, `created_at`) and `incident_events` (audit trail linking clip finalization, alert deliveries, and operator triage edits).
- [ ] Wire `core/` FSM lifecycle hooks so an incident record opens on `Unknown` confirmation, attaches clip/thumbnail paths upon Phase 6 finalization, and links Phase 8 delivery records automatically.
- **Verification:**
  - Run `cargo test -p storage -- incidents`: verify full lifecycle (`open → attach_clip → attach_alert → close → triage`), foreign-key integrity, and concurrent read/write safety under SQLite WAL mode.

### Phase 9.2 — Incident Query, Triage & Escalation API (`core/crates/server`)
- [ ] Implement paginated `GET /api/incidents` with filters (`from`/`to` date range, `disposition` in `{unreviewed, confirmed_intruder, false_positive, resolved}`, `alert_status`, text search on `notes`) plus `GET /api/incidents/stats` (unread/unreviewed count).
- [ ] Implement `PATCH /api/incidents/:id` for updating disposition/notes and `POST /api/incidents/:id/enroll-known` to enroll a false-positive incident's snapshot directly into the Phase 4 Known-People gallery (and trigger `ReloadGallery`).
- [ ] Implement `DELETE /api/incidents/:id` with cascading cleanup of the `.mdat`, `.meta`, `.events.jsonl` sidecar, and JPEG thumbnail files on disk.
- **Verification:**
  - Run `cargo test -p server -- incidents_api`: verify pagination, combined filters, `enroll-known` calling mock gRPC `EnrollPerson` + `ReloadGallery`, and `DELETE` removing both DB rows and all 4 disk files (`.mdat`, `.meta`, `.events.jsonl`, `.jpg`).

### Phase 9.3 — SolidJS Incident Timeline & Triage Workspace (`web/`)
- [ ] Build the **Incidents** page in `web/` displaying filterable incident cards (thumbnail, timestamp, duration, disposition badge, alert delivery status pill) and an unread counter badge in the top nav.
- [ ] Clicking an incident opens a detail drawer embedding the Phase 7 `ClipPlayer` (with synced overlay replay), alert delivery log, disposition buttons (`Confirm Intruder` / `Mark False Positive` / `Resolve`), editable notes, **"Enroll as Known Person"** shortcut, and delete confirmation.
- **Verification:**
  - Run Playwright E2E test: filter incidents by `unreviewed`, open detail drawer, verify `ClipPlayer` loads and plays, add a note + mark `resolved`, assert unread badge decrements, and verify `DELETE` removes the row cleanly.

### Phase 9 E2E Verification & Required Evidence
- **E2E Scenario:** Run a full patrol session producing 2 `Unknown` incidents (e.g., Tester B twice). Open `web/` Incidents workspace: confirm unread badge shows `2`, inspect Incident #1 with synced `ClipPlayer` replay + alert status, mark it `confirmed_intruder` with a note; open Incident #2, click **"Enroll as Known Person"** to add Tester B to the gallery, re-run live patrol and verify Tester B is now classified `Known`, then delete Incident #2 and verify disk files are removed.
- **Pass Thresholds:**
  - Every `Unknown` encounter creates a complete, queryable incident linking video clip, sidecar events, snapshot, and alert delivery status.
  - Enrolling from an incident updates `server/` gallery immediately so subsequent appearances classify as `Known`.
  - Deleting an incident leaves zero orphaned files in `data/clips/`.
- **Required Evidence (`docs/evidence/phase-9/`):**
  - `incident_test_results.txt` — `cargo test` (`storage` + `incidents_api`) and Playwright triage E2E output.
  - `phase9_incident_workflow.mp4` — screen recording of timeline filtering, inline synced clip playback, triage note save, "Enroll as Known Person" → live `Known` recognition, and cascading delete.
  - `sqlite_and_disk_check.txt` — query output + `ls data/clips/` before/after deletion confirming clean cascading cleanup.

---

## Phase 10 — Outdoor ArUco Visual-Anchor Waypoint Patrol

**Milestone Goal:** Enable drift-free multi-point outdoor patrol without GPS using weatherproof printed ArUco visual anchors (mounted on fence posts, garage walls, or porch columns), with continuous monocular depth obstacle avoidance along every transit leg and seamless preemption when an `Unknown` person is detected.

### Phase 10.1 — ArUco Marker Detection & Pose Estimation (`server/` + `core/proto/vision.proto`)
- [ ] Enable `detect_aruco` in `core/proto/vision.proto` and implement `cv2.aruco` detection in `server/` returning marker IDs, normalized centers, bounding area, and estimated distance/yaw offset (also usable as a known-size metric anchor to calibrate monocular depth scale).
- **Verification:**
  - Run `pytest` on a printed ArUco marker fixture video (multiple marker IDs at near/mid/far distances): assert 100% ID accuracy and monotonic distance estimates without degrading person-detection FPS below `15 FPS`.

### Phase 10.2 — Depth-Guarded Waypoint Visual Servoing, Marker-Loss Handling & Preemption (`core/crates/drone-core`)
- [ ] Implement visual servoing to fly ordered waypoint loops (`A → B → C → A`): yaw-scan for next marker ID, center marker, advance under the Phase 5.3 **Depth Obstacle Shield** until target size/distance threshold, then step to the next waypoint.
- [ ] Steer cleanly around newly placed yard obstacles (parked car, trash bin, tree branch) obstructing a waypoint leg via `AvoidObstacle`, then re-acquire the target marker and continue.
- [ ] Handle marker occlusion/loss gracefully (hover + slow search sweep, then safe hover/land if marker cannot be re-acquired within timeout).
- [ ] Ensure `Unknown` person detection preempts waypoint navigation immediately into `Investigate`/`Follow` and resumes the interrupted waypoint leg once `SearchLost` returns to `Patrol`.
- **Verification:**
  - Run `drone-sim` integration tests:
    - Complete `A → B → C → A` loop asserting ordered waypoint arrival without overshooting safe speed clamps.
    - Place an obstacle on leg `A → B` → assert `AvoidObstacle` detours cleanly and re-acquires `B`.
    - Inject an `Unknown` person mid-leg `B → C` → assert immediate preemption into `Follow` and clean resumption toward `C` after the person leaves.
    - Remove marker `C` mid-leg → assert marker-lost search timeout transitions safely to hover/land.

### Phase 10.3 — ArUco Route Editor & Waypoint Telemetry UI (`web/` + `core/crates/storage`)
- [ ] Persist ordered ArUco waypoint routes (`waypoints_json`) in SQLite `patrol_zones` and expose REST CRUD endpoints.
- [ ] Add an ArUco route editor to `web/` (add/reorder marker IDs, target approach size, hover dwell time) and render live active-waypoint progress + detected marker `<svg>` outlines on the console HUD.
- **Verification:**
  - Run `cargo test -p storage -- patrol_zones` and Playwright E2E test creating a 3-marker route in `web/`, verifying persistence across reload, and confirming marker `<svg>` overlays + active waypoint badge update from telemetry.

### Phase 10 E2E Verification & Required Evidence
- **E2E Scenario:** Configure a 3-marker ArUco route (`A → B → C`) in `web/`. Run the waypoint patrol (outdoor yard `sim:scene` + calm-wind outdoor Loiley X69 flight with weatherproof markers on yard posts/stands): fly `A → B` around a yard obstacle, have an `Unknown` person walk across leg `B → C` (triggering `Follow`, Phase 6 recording, Phase 8 alert, and Phase 9 incident log entry), then step away so the drone resumes and reaches `C` and loops back to `A`.
- **Pass Thresholds:**
  - Drone navigates `A → B → C → A` in exact configured order with zero obstacle collisions and zero manual stick intervention.
  - Mid-leg `Unknown` detection preempts within `< 200 ms`, records/alerts cleanly, and resumes the remaining leg automatically.
- **Required Evidence (`docs/evidence/phase-10/`):**
  - `aruco_eval_results.txt` — `pytest` ArUco accuracy/latency + `drone-sim` waypoint/obstacle/preemption test output.
  - `waypoint_trace.csv` — timestamped log of active target marker ID, marker distance/error, 5-sector depth clearances, FSM state transitions, and preemption/resume timestamps.
  - `phase10_aruco_patrol_demo.mp4` — recording of the full `A → B → C → A` ArUco loop with obstacle detour and mid-leg `Unknown` follow preemption/resumption.

---

## Phase 11 — Production Hardening (OpenVINO Model Server)

**Milestone Goal:** Switch ML inference from local dev CPU models to **OpenVINO Model Server (`openvino/model_server`)** for production throughput on Intel CPU/iGPU/NPU (enabling simultaneous YOLO26n + YOLO26n-depth + SCRFD + ArcFace), package `core/`, `server/`, `ovms`, and `web/` for repeatable single-command deployment, add optional operator authentication and diagnostics, and prove resilience under faults and sustained operation.

### Phase 11.1 — OpenVINO IR Model Export & OVMS Integration (`server/` + `ovms/`)
- [ ] Add reproducible model-export scripts converting **YOLO26n-depth** (`384×384` default / `320×320` fast), **YOLO26n** (person-only `(1,5,2100)`), **SCRFD**, and **ArcFace** into **OpenVINO IR v11** (`.xml` + `.bin`, `opset <= 11` for OVMS `2023.0-gpu` compatibility, `NHWC UINT8` fused `PrePostProcessor`, `FP16`-compressed weights, `FP32` output) arranged in an OVMS model repository (`models/<model_name>/1/` + `config.json`).
- [ ] Implement `OvmsKServeBackend` (`ML_BACKEND=ovms`) in `server/` using KServe v2 Binary JPEG REST (`:8000`, `kserve-rest-jpeg`, proven fastest on Intel UHD 600 GPU) with optional KServe v2 gRPC (`:9000`) as a drop-in swap for `LocalCpuBackend` with zero changes to `core/` or `web/`.
- [ ] Support Intel iGPU acceleration via pinned `openvino/model_server:2023.0-gpu` (`--device /dev/dri`, compatible with Intel GeminiLake UHD Graphics 600) with automatic CPU (`AUTO` / `CPU`) fallback.
- **Verification:**
  - Run parity test suite (`pytest` against live OVMS container): assert YOLO26n bounding-box IoU $\ge 0.95$, ArcFace cosine-similarity delta $\le 0.01$, and YOLO26n-depth 5-sector clearance relative error $\le 10\%$ (and `< 1 cm` MAE vs PyTorch at equal resolution) with 100% `BLOCKED` alert agreement between `ML_BACKEND=local_cpu` and `ML_BACKEND=ovms`.
  - Benchmark `AnalyzeFrame` p50/p95 latency under `ML_BACKEND=ovms` vs `ML_BACKEND=local_cpu` and confirm full-rate simultaneous person + depth throughput with lower CPU load.

### Phase 11.2 — Unified Packaging, Supervision & Optional Operator Auth
- [ ] Build production static assets for `web/` (served directly by `core/` or reverse proxy) and provide a unified Linux launcher (`justfile` / `docker-compose` / `systemd` unit files) supervising `core/`, `server/`, and `ovms` (mounting `/dev/dri` when Intel iGPU is available).
- [ ] Add optional **single-operator Argon2 password + HTTP-only session auth** middleware in `core/crates/server` (and login screen in `web/`) enabled via config for LAN/Tailscale access while remaining zero-friction on localhost dev.
- [ ] Add strict startup configuration validation (required env vars, UDS socket/port conflicts, writable `data/` directory, OVMS endpoint/models present) with actionable error messages and automatic restart on crash.
- **Verification:**
  - Cold-start test from a clean environment using a single command (`just up` or `docker compose up`): verify `core/`, `server/`, and `ovms` report healthy within `20 s` and `web/` loads from the production bundle with zero dev-server dependency.
  - Auth test: enable Argon2 auth → assert unauthenticated `/api/*` and `/ws/control` return `401 Unauthorized`, and valid login establishes session and unlocks controls.
  - Boot with invalid config (missing model repository / bad port) → assert fast fail with clear diagnostic exit message.

### Phase 11.3 — Observability, Structured Logging & Diagnostics Panel (`core/` + `server/` + `web/`)
- [ ] Expose `/health` (liveness/readiness across `core/`, UDS gRPC `server/`, OVMS `/v2/health/ready`, SQLite, and `retina` video ingest) and `/metrics` (25 Hz RC tick jitter p50/p99, video FPS, ML & depth inference p95, active `ML_BACKEND`, active WS clients, clip disk usage, RSS memory).
- [ ] Configure structured JSON log rotation so logs never fill disk during long runs.
- [ ] Add a **System Diagnostics** panel in `web/` displaying live health checks (including OVMS readiness), latency/jitter sparklines, and storage headroom.
- **Verification:**
  - Integration test querying `/health` and `/metrics` in healthy vs degraded states (`ovms` stopped, `server/` stopped, RTSP disconnected) → assert accurate component-level status codes and metric values.
  - Playwright test confirming the `web/` Diagnostics panel renders live health indicators and flips to degraded when a fault is injected.

### Phase 11.4 — Fault-Injection, Soak Testing & Recovery Validation
- [ ] Build an automated chaos & soak test harness exercising:
  - `kill -9` on `server/` or `ovms` mid-patrol → `core/` enters safe hover within `500 ms` (both ML heartbeat and depth-stale shield trigger), supervisor restarts the crashed service, and inference resumes automatically within `15 s`.
  - Simulated RTSP network drop (`5 s` blackout) → hover + `retina` automatic reconnect without manual restart.
  - 30-minute continuous outdoor-yard simulator patrol (`ML_BACKEND=ovms`) + periodic obstacles & `Unknown` recording/alert soak test monitoring RSS memory, file descriptors, SQLite WAL size, and RC loop jitter.
- **Verification:**
  - Assert zero unhandled panics/crashes, flat RSS memory & open FD count over 30 minutes, RC jitter p99 `< 5 ms`, and 100% automatic recovery across all injected faults.

### Phase 11 E2E Verification & Required Evidence
- **E2E Scenario:** Cold-boot the full production bundle (`core/` + `server/` + `ovms` + built `web/`) via the single launcher with `ML_BACKEND=ovms` and Argon2 auth enabled. Log in via `web/`, run a 30-minute continuous soak session with periodic obstacles and `Unknown` events (recording + alerts + incident log), then inject three live faults mid-run: (1) `kill -9` on `ovms`, (2) `kill -9` on `server/`, and (3) `5 s` RTSP drop, verifying live Diagnostics updates and automatic recovery without operator intervention.
- **Pass Thresholds:**
  - Cold start reaches `200 OK` on `/health` (including OVMS ready) in `< 20 s`; unauthenticated requests are rejected with `401`.
  - OVMS matches dev CPU accuracy (YOLO IoU $\ge 0.95$, ArcFace delta $\le 0.01$, Depth clearance error $\le 10\%$ & 100% `BLOCKED` agreement) with lower p95 latency.
  - 30-minute soak maintains RC loop jitter p99 `< 5 ms`, steady FPS, and `< 5%` RSS memory drift after warmup.
  - All injected faults trigger safe hover within watchdog limits and self-heal within `15 s`.
- **Required Evidence (`docs/evidence/phase-11/`):**
  - `ovms_parity_and_bench.json` — dev CPU vs prod OVMS accuracy parity (YOLO26n, SCRFD/ArcFace, YOLO26n-depth) and p50/p95 latency comparison.
  - `cold_start_and_recovery_log.txt` — combined launcher logs proving `< 20 s` cold start, `ovms`/`server/` `kill -9` restart recovery, and RTSP reconnect.
  - `soak_30min_metrics.json` (plus RSS/FD/jitter summary) — time-series snapshot proving zero leaks and `< 5 ms` RC jitter over 30 minutes.
  - `phase11_diagnostics_recovery.png` (or `.mp4`) — `web/` login + Diagnostics view showing OVMS status, fault detection, and return to healthy green state.

---

## Risk Register & Mitigations

| Risk | Likelihood | Impact | Mitigation |
| :--- | :---: | :---: | :--- |
| **Monocular depth scale drift or missed thin obstacles (wires, bare branches, glass)** | High | High | Use YOLO26n-depth (`384×384` default with per-resolution/FOV scalar calibration) + near-quantile 5-sector pooling + temporal EMA + conservative `BLOCKED` margin (`1.3 m`) + pre-flight visual site check; optionally anchor scale against detected person heights and ArUco markers (Phases 3.4, 5.3, 10.1). |
| **Outdoor wind gusts, bright sun glare, or high-altitude optical-flow loss** | High | High | Restrict outdoor X69 flight to calm/light breeze (`< 3–4 m/s`) and low altitude (`1.5–4 m` over textured ground); require ground-only gyro calibration before takeoff; fail-safe depth washout (`OBSTACLE_UNKNOWN`) to hover; test under `x69_outdoor_breeze` in `sim:scene` (Phases 3.4, 5.1, 5.3). |
| **Forward-only camera blind spots (rear/lateral collision during retreat or sideways drift)** | Medium | High | Disable autonomous lateral roll, cap autonomous backward retreat to tiny bounded pulses (`<= 0.15`), prefer yaw-in-place toward open forward view in `AvoidObstacle`, and clamp forward pitch whenever camera tilt is steeply downward (Phase 5.3). |
| **Brushed motor wear / battery sag on X69** | High | Medium | Enforce conservative 5-min flight-time watchdog (Phase 2.4); run 80%+ of development and regression tests in `drone-sim` (Phase 1.2); keep spare X69 motor/battery packs for live outdoor flights. |
| **Person walks away (back of head only, no face visible)** | High | Medium | Track-level `Pending → Unknown` timeout (`T_verify`) ensures unverified people aren't ignored indefinitely; sticky `Known` per `track_id` avoids re-flagging known people who turn around (Phase 4.2). |
| **Unverified X69 one-shot RC flags (`takeoff`/`land`/`calibrate`)** | Medium | High | Explicitly gated as Phase 2.2 live packet-capture verification before enabling autonomous flight. |
| **CPU inference latency spikes during dev or OVMS outage in prod** | Medium | High | Strict process isolation (`core/` ↔ `server/` UDS gRPC), latest-frame drop slot, configurable CPU depth frame striding, `500 ms` Rust inference + depth-stale watchdogs that force safe hover (Phases 3.1, 5.3), and OpenVINO IR acceleration via OVMS in production (Phase 11.1). |
| **Browser HEVC incompatibility on Linux** | Medium | Medium | Detect browser codec support in `ClipPlayer` and automatically request `?codec=h264` on-the-fly `h264_vaapi`/`libx264` fallback from `core/crates/media-ffi` (Phase 7.1 & 7.3). |
| **Disk exhaustion or corrupt recordings on crash/E-Stop** | Medium | Medium | SentryShot-style crash-safe `.mdat`/`.meta` continuous writes (partial trailing sample truncation) and configurable FIFO disk quota eviction (Phase 6.2–6.3). |
| **Alert spam or slow external webhooks blocking flight** | Medium | Medium | Decoupled async alert bus with per-track deduplication, per-channel cooldowns, and bounded retries (Phase 8.1–8.2). |

