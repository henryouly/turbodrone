# Proof of Work — Monocular Metric Depth Estimation on OVMS (`2023.0-gpu`)

## 1. Visual Output (Live OVMS `yolo26n_depth` + `yolo26n` Fusion)

Side-by-side RGB (left: per-person metric distance + 3-zone forward obstacle clearance HUD) and `COLORMAP_INFERNO` metric depth map in meters (right: warm/bright = near, dark purple = far):

| Outdoor Street (`bus.jpg`, `3.0 m → 23.5 m`) | Close Foreground (`zidane.jpg`, `1.6 m → 3.6 m`) |
|---|---|
| ![bus fused depth](docs/bus_fused_depth.jpg) | ![zidane fused depth](docs/zidane_fused_depth.jpg) |
| Pedestrians `4.3 m–4.8 m`, bus `~6–9 m`, buildings `15–23 m`; `NAV: CLEAR_AHEAD` | Foreground person `1.7 m`, second person `1.9 m`, crowd dark purple behind; `NAV: STEER_LEFT` (caution `<3.0 m`) |

---

## 2. Numerical Parity vs. Native PyTorch (`cli.py compare-pytorch`)

Both resolutions exported to ONNX opset 12 load `AVAILABLE` in `openvino/model_server:2023.0-gpu` and match native Ultralytics PyTorch `yolo26n-depth.pt` to **<1 cm MAE**:

| Resolution | GFLOPs | OVMS Min/Med/Max (`bus.jpg`) | PyTorch Min/Med/Max | MAE (m) | Abs Rel Diff | `δ1` Agreement |
|---|---|---|---|---|---|---|
| `512×512` | 20.8 | `2.994 / 7.111 / 23.465 m` | `2.994 / 7.112 / 23.464 m` | **0.0065 m** | `0.075%` | **1.00000** |
| `384×384` | 11.7 | `3.737 / 8.842 / 24.039 m` | `3.737 / 8.843 / 24.046 m` | **0.0094 m** | `0.100%` | **1.00000** |

---

## 3. Resolution vs. Latency Sweep (`cli.py benchmark --runs 10 --with-person`, CPU Fallback)

| Depth Resolution | Mean Depth Infer | Mean Depth Total (p50 / p95) | Depth FPS | Fused Depth + YOLO26n Person | Fused FPS |
|---|---|---|---|---|---|
| `512×512` | 424.04 ms | 430.46 ms (`420.3 / 482.9 ms`) | 2.32 FPS | 593.10 ms | 1.69 FPS |
| `384×384` | **218.45 ms** (**1.94× faster**) | **223.74 ms** (`216.0 / 254.6 ms`) | **4.47 FPS** | **386.14 ms** | **2.59 FPS** |

### Comparison vs. Person-Only (`yolo26n`) and `Depth Anything V2 Small` (Same VM & OVMS `2023.0-gpu`)

| Model / Pipeline | Params / ONNX Size | Mean Infer | Mean End-to-End (p50) | FPS | Speed vs. `yolo26n-depth` | Output Type | License |
|---|---|---:|---:|---:|---|---|---|
| `yolo26n` person-only (`640`) | 2.41M (`9.5 MB`) | 168.2 ms | 177.8 ms (`174.8 ms`) | 5.62 | Baseline detector | Person boxes `(1,300,6)` | AGPL-3.0 |
| **`yolo26n-depth` (`384`)** | **6.35M (`19.8 MB`)** | **218.5 ms** | **223.7 ms (`216.0 ms`)** | **4.47** | **5.0× faster than DAv2-S `392`** | **Metric meters** | AGPL-3.0 |
| **`yolo26n-depth` (`512`)** | **6.35M (`19.8 MB`)** | **424.0 ms** | **430.5 ms (`420.3 ms`)** | **2.32** | **5.3× faster than DAv2-S `518`** | **Metric meters** | AGPL-3.0 |
| `Depth Anything V2 Small` (`392`) | 24.8M (`99.1 MB`) | 1,116.7 ms | 1,123.7 ms (`1,121.9 ms`) | 0.89 | 1.0× | Relative inverse depth | **Apache-2.0** |
| `Depth Anything V2 Small` (`518`) | 24.8M (`99.1 MB`) | 2,283.8 ms | 2,296.3 ms (`2,302.7 ms`) | 0.44 | 1.0× | Relative inverse depth | **Apache-2.0** |

### Key Research Findings for Drone Deployment
1. **Resolution-Dependent Metric Scale Shift:** Lowering input resolution from `512×512` to `384×384` cuts latency nearly in half (`1.94×`), while keeping `1.000` parity with PyTorch—but shifts absolute meter estimates upward by ~24% (`7.11 m` → `8.84 m` median on `bus.jpg`) due to camera-focal-length/pixel-scale priors from `768×768` training. Calibrate a single scalar multiplier per drone camera FOV + chosen resolution before setting hard obstacle-stop distances.
2. **BBox vs. Silhouette Depth Sampling:** Sampling the inner torso (`30%..70%` width, `20%..65%` height) gives tight person distances (`4.34 m`, `4.81 m`) for upright subjects, but wide stride poses at frame edges (e.g., far-right walker in `bus.jpg`: `median=7.24 m`, `p10=5.63 m`) can include background behind the torso; pairing with a lower percentile (`p15`–`p25`) or `yolo26n-seg` person masks removes background bleed.
3. **Pure Binary KServe v2 REST:** Because `yolo26n-depth` has a single output tensor (`output0 [1,1,H,W]`), OVMS `2023.0-gpu` returns pure raw FP32 bytes (`1.0 MB` at `512×512`, `0.59 MB` at `384×384`) without hitting the multi-output JSON bug seen on SCRFD.

---

## 4. Unit Tests (`python -m pytest -v`)

```text
tests/test_depth.py::test_preprocess_and_postprocess_shapes PASSED       [ 25%]
tests/test_depth.py::test_obstacle_zones_steer_toward_clearer_side PASSED [ 50%]
tests/test_depth.py::test_sample_box_distance_ignores_far_background_corners PASSED [ 75%]
tests/test_depth.py::test_render_depth_panel_outputs_side_by_side_bgr PASSED [100%]

============================== 4 passed in 0.44s ===============================
```
