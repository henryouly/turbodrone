# Design Document: On-Device Known People Recognition Prototype (OVMS)

## 1. Goal & Scope

Design and build an on-device **Known People Recognition** research prototype running entirely on **OpenVINO Model Server (`openvino/model_server:2023.0-gpu`)**, extending the [YOLO26n person detection prototype](../ovms_yolo26n/).

Given an image or live drone/camera video stream, the system must:
1. Detect every person in the frame.
2. Determine whether each person is an **enrolled ("known") identity** (e.g., `alice`, `bob`) or an **`unknown`** person (open-set recognition).
3. Maintain identity continuity even when a known person briefly turns away from the camera or walks at an oblique angle where their face is occluded.
4. Keep all biometric templates **100% local on-device** (no cloud calls, no raw face images uploaded).

---

## 2. Why a Hybrid Architecture (Face + Body Re-ID + Session Tracking)?

A naive face-only pipeline breaks down on drones and indoor surveillance cameras:
- **Face-only failure mode:** When an enrolled person turns sideways, walks away from the drone, or stands >4 m from a wide-angle camera, face detection drops out and the person immediately reverts to `unknown` (causing follow-me loss or false intruder alerts).
- **Body-only Re-ID failure mode:** Full-body appearance embeddings (`OSNet`) match clothing and silhouette, so they cannot recognize someone reliably across days when they change outfits.

### Two-Tier Hybrid Solution
| Tier | Modality | Persistence | Role |
|---|---|---|---|
| **Tier 1 (Primary Biometric)** | **SCRFD-500MF + 5-pt Alignment + ArcFace MobileFaceNet (512-D)** | **Persistent** (local `gallery/known_people.json`) | Authoritative identity across days, lighting, and outfits. Required to *establish* a `known` identity. |
| **Tier 2 (Session Continuity)** | **YOLO26n + OMZ OSNet-LCT Body Re-ID (256-D) + Temporal Tracker** | **Ephemeral** (RAM only, TTL-bounded per session) | Once Tier 1 confirms a track as a known person, binds a temporary body appearance vector to that identity so recognition survives head turns, partial occlusion, and brief re-entry within the same session. |

**Security / False-Accept Invariant:** Tier 2 (body Re-ID) can *only* inherit an identity that Tier 1 (face recognition) already verified during the active session; it never creates a permanent gallery entry and expires automatically after `session_body_ttl_s`.

---

## 3. System Architecture & Data Flow

```mermaid
flowchart TD
    Frame["Input Frame (BGR Image / RTSP / Drone Feed)"]
    Frame --> YOLO["OVMS: yolo26n (1x3x640x640 -> 1x300x6)<br/>Person Detection"]
    Frame --> SCRFD["OVMS: scrfd_500m (1x3x640x640 -> 9 FPN tensors)<br/>Face Boxes + 5-Point Landmarks"]

    YOLO --> Assoc["Person-Face Association<br/>(Containment + Upper-Body Bias)"]
    SCRFD --> Assoc

    Assoc -->|"Has Visible Face"| QGate["Face Quality Gate<br/>(min size >= 32px, score >= 0.50, Laplacian sharpness)"]
    QGate -->|"Pass"| Align["5-Point Similarity Transform<br/>(112x112 Canonical ArcFace Crop)"]
    Align --> ArcFace["OVMS: arcface_mbf (1x3x112x112 -> 1x512)<br/>L2-Normalized Face Embedding"]
    ArcFace --> Gallery["Open-Set Gallery Matcher<br/>(Multi-Template Cosine >= T_face & Margin >= M)"]

    Assoc -->|"Body Crop (128x256)"| ReID["OVMS: person_reid (1x3x256x128 -> 1x256)<br/>L2-Normalized Body Embedding"]

    Gallery --> Tracker["Session Identity Tracker<br/>(IoU + Body Re-ID Association, Temporal Voting,<br/>Ephemeral Face->Body Binding)"]
    ReID --> Tracker

    Tracker --> Output["RecognizedPerson[]<br/>{identity, is_known, confidence, match_source, track_id, bboxes}"]
```

---

## 4. Model Selection (All 4 Verified on `openvino/model_server:2023.0-gpu`)

All four models are served concurrently from a **single** `openvino/model_server:2023.0-gpu` container (`~28.4 MB` total on disk), communicating via KServe v2 **binary** REST (`:8000`) to avoid JSON float serialization overhead:

| OVMS Model Name | Model / Source | Format | Input Tensor | Output Tensor(s) | Footprint | License / Notes |
|---|---|---|---|---|---|---|
| `yolo26n` | Ultralytics YOLO26n | ONNX opset 12 (`nms=True`) | `images` `[1,3,640,640]` FP32 RGB `0..1` | `output0` `[1,300,6]` | 9.5 MB | End-to-end person boxes (COCO class 0) |
| `scrfd_500m` | InsightFace `buffalo_sc` (`det_500m.onnx`) | ONNX opset 11 (static shape `1,3,640,640`) | `input.1` `[1,3,640,640]` FP32 RGB `(x-127.5)/128` | 9 tensors across strides 8/16/32 (scores, boxes, 5-pt kps) | 2.5 MB | Fast 500 MFLOP face + 5-landmark detector |
| `arcface_mbf` | InsightFace `buffalo_sc` (`w600k_mbf.onnx`) | ONNX opset 11 (static shape `1,3,112,112`) | `input.1` `[1,3,112,112]` FP32 RGB `(x-127.5)/127.5` | `516` `[1,512]` | 13.6 MB | MobileFaceNet WebFace600K (~99.7% LFW) |
| `person_reid` | OpenVINO OMZ `person-reidentification-retail-0287` | OpenVINO 2022.3 IR (`.xml`/`.bin`) | `data` `[1,3,256,128]` FP32 BGR `0..255` | `reid_embedding` `[1,256]` | 2.8 MB | OSNet-LCT (0.56 GFLOPs, 92.9% Market-1501 rank@1) |

### Why OVMS 2023.0 Static Shapes Matter
InsightFace ONNX models ship with dynamic input dimensions (`[1, 3, ?, ?]` and `[?, 3, 112, 112]`). Pinning `"shape": "(1,3,640,640)"` and `"shape": "(1,3,112,112)"` in `models/config.json` enables clean compilation on both CPU and Intel GPU OpenCL plugins inside `openvino/model_server:2023.0-gpu`.

---

## 5. Open-Set Recognition & Decision Logic

### 5.1 Multi-Template Gallery Representation
Each enrolled person `p` stores:
- `templates`: list of `K` L2-normalized 512-D face embeddings (recommended 3–5 photos covering front, slight left/right yaw, and indoor/outdoor lighting).
- `centroid`: L2-normalized mean of `templates`.

### 5.2 Similarity & Open-Set Rejection Rule
Given a query L2-normalized face embedding $q$:
1. For every enrolled person $p$:
   $$s_{\max}(p) = \max_{t \in T_p} (q \cdot t), \qquad s_{\text{cent}}(p) = q \cdot c_p$$
   $$S(p) = 0.7 \cdot s_{\max}(p) + 0.3 \cdot s_{\text{cent}}(p)$$
   *(Blending max-template with centroid handles pose variation via $s_{\max}$ while resisting single noisy templates via $s_{\text{cent}}$.)*
2. Sort scores descending: $(p_1, S_1), (p_2, S_2), \dots$
3. **Decision rule:**
   - **Known (`p_1`)** iff $S_1 \ge T_{\text{face}}$ (default `0.40`) **and** $(S_1 - S_2) \ge M_{\text{margin}}$ (default `0.05`, when $\ge 2$ identities are enrolled).
   - **Unknown** otherwise (still reporting `best_candidate` and `best_score` in debug JSON for calibration).

### 5.3 Face Quality Gate
Before running gallery matching (or accepting an enrollment sample), each face passes:
- `min(width, height) >= 32 px` (configurable; prevents matching tiny blurred distant heads).
- `scrfd_score >= 0.50`.
- Sharpness check (`cv2.Laplacian(gray_112, CV_64F).var() >= min_sharpness`, default `20.0` for recognition / `40.0` for enrollment).

---

## 6. Hybrid Temporal Tracker State Machine

For video / RTSP streams:

```mermaid
stateDiagram-v2
    [*] --> Unidentified: New person track
    Unidentified --> TentativeKnown: Face match == name (1 vote)
    TentativeKnown --> ConfirmedKnown: Confirm votes reached (K frames)<br/>Bind ephemeral body Re-ID to name
    TentativeKnown --> Unidentified: Conflicting face / timeout
    ConfirmedKnown --> ConfirmedKnown: Face match confirms<br/>or Body Re-ID / IoU tracks while turned away
    ConfirmedKnown --> Unidentified: Stronger conflicting face match (2x)
    Unidentified --> ConfirmedKnown: Session Body Re-ID >= T_body (0.72)<br/>within TTL (re-entry without face)
```

- **Single-image mode (`--image`):** uses `confirm_votes=1` stateless matching.
- **Video / stream mode (`--source`):** uses `confirm_votes=2` (default) to suppress single-frame false positives from motion blur, and keeps identity via `track_memory` / `body_reid` when the face is temporarily invisible.

---

## 7. Enrollment, Privacy & Storage

- **Storage path:** `gallery/known_people.json` (git-ignored by default).
- **Stored data:** Only `name`, `created_at`, L2-normalized 512-D float vectors, and optional source filename/quality score—**raw photos are not required at runtime**.
- **CLI operations:** `enroll`, `list`, `remove`, `recognize`, `benchmark`, `evaluate`.

---

## 8. Research Evaluation Plan

Built directly into `cli.py evaluate --dataset <dir>`:
- Given a directory with one subfolder per person (`alice/`, `bob/`, `stranger_1/`, ...), splits enrolled vs. probe samples and evaluates:
  1. **Known Identification Rate (DIR / Rank-1 accuracy)** on held-out photos of enrolled people.
  2. **Unknown Rejection Rate (1 - FAR)** on photos of unenrolled people.
  3. **Threshold Sweep** across $T_{\text{face}} \in [0.25, 0.65]$ to choose an operating point tailored to drone camera quality.
  4. **Per-Stage Latency Breakdown** (`yolo26n`, `scrfd_500m`, `arcface_mbf`, `person_reid`) to verify frame-rate feasibility.

---

## 9. Integration Path into TurboDrone

Once validated on target Intel GPU hardware, [`KnownPeopleRecognizer`](pipeline.py) plugs directly into `backend/plugins/follow/follow_plugin.py` (or a new surveillance alert plugin):
- **Follow-Owner Mode:** Follow only `det.identity == target_owner` (ignores bystanders instead of locking onto the largest person box).
- **Intruder / Unknown Alert Mode:** Trigger an event/recording only when a track persists as `status == "unknown"` for `> N` seconds.
