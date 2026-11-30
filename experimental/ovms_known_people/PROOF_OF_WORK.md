# Proof of Work — On-Device Known People Recognition on OVMS (`2023.0-gpu`)

## 1. Visual Verification (Live 4-Model OVMS Inference)

**Test Protocol:** Enrolled `Zidane` using **1 completely independent Wikimedia Commons portrait** (`Zinedine_Zidane_by_Tasnim_03.jpg` — calm frontal portrait, different year/lighting/clothes), then ran live open-set recognition against `openvino/model_server:2023.0-gpu` serving all 4 models (`yolo26n`, `scrfd_500m`, `arcface_mbf`, `person_reid`).

| Cross-Photo Recognition (`zidane.jpg`) | Open-Set Rejection (`bus.jpg` — 0% False Accepts) | Hybrid Face → Body Re-ID Re-Entry (Face Occluded) |
|---|---|---|
| ![zidane.jpg recognized](docs/zidane_recognized.jpg) | ![bus.jpg all unknown](docs/bus_recognized.jpg) | ![zidane occluded body re-id](docs/zidane_occluded_reid.jpg) |
| `Zidane` recognized (`0.48`, 3/4 shouting profile) while person next to him is `UNKNOWN (-0.01)` | All 4 strangers rejected (`-0.11`, `-0.08`, and 2 face-less tracks) | After track expiry with face hidden, `Zidane` is re-identified (`0.84 [body_reid]`) while stranger stays `UNKNOWN` |

---

## 2. All 4 Models Loaded Concurrently in One `openvino/model_server:2023.0-gpu` Container

```text
[serving][info] Loaded model yolo26n;     shape: (1,3,640,640) -> (1,300,6)      STATUS: AVAILABLE
[serving][info] Loaded model scrfd_500m;  shape: (1,3,640,640) -> 9 FPN outputs  STATUS: AVAILABLE
[serving][info] Loaded model arcface_mbf; shape: (1,3,112,112) -> (1,512)        STATUS: AVAILABLE
[serving][info] Loaded model person_reid; shape: (1,3,256,128) -> (1,256)        STATUS: AVAILABLE
```

Total on-disk footprint for all 4 models combined: **~28.4 MB**.

### Important OVMS 2023.0 Engineering Finding
When requesting KServe v2 REST `binary_data: true` on a **multi-output** model (`scrfd_500m`, 9 outputs), `openvino/model_server:2023.0-gpu` serializes the first 8 outputs as JSON `"data"` and only appends the final output (`499`) in the trailing binary buffer. [`ovms_client.py`](ovms_client.py) handles both mixed JSON/binary and pure multi-output binary responses seamlessly.

---

## 3. Live Cross-Photo & Hybrid Turnaround Verification Output

### Cross-Photo Open-Set Cosine Separation
| Probe Person | True Identity | Cosine Score vs `Zidane` | Decision (`T=0.40`) |
|---|---|---|---|
| `zidane.jpg` Person #2 (3/4 shouting profile) | `Zidane` (Known) | **`0.4779`** | **`known` (`Zidane`)** |
| `zidane.jpg` Person #1 (Carlo Ancelotti) | Unenrolled | `-0.0076` | **`unknown`** |
| `bus.jpg` Person #1 (sunglasses) | Unenrolled | `-0.1110` | **`unknown`** |
| `bus.jpg` Person #2 (sunglasses) | Unenrolled | `-0.0775` | **`unknown`** |
| `bus.jpg` Person #3 & #4 (profile / partial) | Unenrolled | `N/A` (no face) | **`unknown`** |

### Hybrid Face → Ephemeral Body Re-ID Turnaround Test
```text
frame1_face_vote1            [(1, 'unknown', False, -0.008, 'none', True),         (2, 'unknown', False, 0.478, 'face_tentative', True)]
frame2_face_confirm          [(1, 'unknown', False, -0.008, 'none', True),         (2, 'Zidane',  True,  0.478, 'face', True)]
frame3_occluded_track_memory [(1, 'unknown', False, -0.009, 'none', True),         (2, 'Zidane',  True,  0.478, 'track_memory', False)]
frame4_reentry_body_reid     [(3, 'unknown', False, -0.009, 'none', True),         (4, 'Zidane',  True,  0.844, 'body_reid', False)]
```

---

## 4. Per-Stage Benchmark (`cli.py benchmark --runs 10`, CPU Fallback in VM)

| Stage / OVMS Model | Mean Latency (CPU Fallback) | Notes |
|---|---|---|
| `yolo26n` (1 frame) | 160.13 ms | Person detection |
| `scrfd_500m` (1 frame) | 283.80 ms | Includes OVMS 2023.0 JSON serialization of 8/9 FPN outputs over REST (gRPC `:9000` or OVMS 2026 avoids this) |
| `arcface_mbf` (2 faces) | 45.29 ms (~22.6 ms/face) | 512-D face identity embedding |
| `person_reid` (2 bodies) | 33.47 ms (~16.7 ms/body) | 256-D OSNet-LCT full-body Re-ID |
| **Total End-to-End** | **524.32 ms** (p50 `506.69 ms`, p95 `599.96 ms`) | On Intel iGPU (`/dev/dri`, `target_device: GPU`), inference time drops dramatically |

---

## 5. Unit Tests (`pytest -v`)

```text
tests/test_face_alignment.py::test_preprocess_scrfd_aspect_and_normalization PASSED [ 16%]
tests/test_face_alignment.py::test_decode_scrfd_outputs_recovers_box_and_landmarks PASSED [ 33%]
tests/test_face_alignment.py::test_align_face_112_recovers_canonical_landmarks PASSED [ 50%]
tests/test_face_alignment.py::test_face_quality_gate_rejects_small_and_blurry PASSED [ 66%]
tests/test_gallery.py::test_gallery_enroll_match_and_unknown_rejection PASSED [ 83%]
tests/test_tracker.py::test_face_confirmation_and_turnaround_persistence PASSED [100%]

============================== 6 passed in 1.02s ===============================
```
