# On-Device YOLO26n Person Detection via OpenVINO Model Server (OVMS)

Research prototype for running Ultralytics **YOLO26n** person detection on-device using [OpenVINO Model Server](https://github.com/openvinotoolkit/model_server) in Docker (EdgeX `edgex-network`, Intel GPU via `/dev/dri`, REST on port `8000`, gRPC on port `9000`).

## Architecture

```text
Drone Frame / Image / RTSP
        │
        ▼
  detector.py (letterbox 640×640, RGB, float32 NCHW)
        │  KServe v2 Binary REST (:8000) or gRPC (:9000)
        ▼
  OVMS Container (openvino/model_server:2023.0-gpu)
    ├── /models/config.json  (target_device: GPU, PERFORMANCE_HINT: LATENCY)
    └── /models/yolo26n/1/yolo26n.onnx  (opset 12, end-to-end (1, 300, 6))
        │  7.2 KB float32 response
        ▼
  detector.py (filter COCO class 0 = person, unscale boxes, ~0.2 ms)
```

## Key Research Findings (Verified Live)

1. **`openvino/model_server:2023.0-gpu` + OpenVINO IR vs. ONNX Opset 12**
   - Exporting `yolo26n.pt` directly to OpenVINO IR with modern `openvino` (2026.x) emits **opset14** layers (`MaxPool`), which `openvino/model_server:2023.0-gpu` (OpenVINO backend `2023.0.0.10926`) rejects at load time:
     ```text
     Cannot create MaxPool layer __module.model.9.m/aten::max_pool2d/MaxPool id:185 from unsupported opset: opset14
     ```
   - **Solution that works unmodified with `openvino/model_server:2023.0-gpu`:** export `yolo26n.pt` to **ONNX opset 12** (`export_model.py` default). OVMS 2023.0's built-in ONNX frontend compiles it cleanly to OpenVINO 2023.0 at startup.
   - If you upgrade to a newer OVMS image (e.g. `OVMS_IMAGE=openvino/model_server:2026.4.1-gpu`), you can also export native OpenVINO IR (`--format openvino --half` for FP16 on Intel GPU, or `--int8`).

2. **End-to-End `(1, 300, 6)` Export**
   - Exporting with embedded end-to-end postprocessing (`nms=True`, default in `export_model.py`) loads cleanly in OVMS 2023.0-gpu, reduces the response tensor from `(1, 84, 8400)` (~2.8 MB) to `(1, 300, 6)` (**7.2 KB**), and drops client postprocessing to **~0.2 ms**.
   - `detector.py` automatically decodes both `(1, 300, 6)` and raw `(1, 84, 8400)` outputs.

3. **Wire Protocol Latency Matters (16× difference)**
   - Measured against live `openvino/model_server:2023.0-gpu` (CPU fallback on Xeon 2.30 GHz VM, `640×640` FP32):
     | Protocol | Port | Mean Inference Round-Trip | Notes |
     |---|---|---|---|
     | `kserve-rest-binary` (default) | 8000 | **~168 ms** (CPU) | Sends raw FP32 bytes via `Inference-Header-Content-Length`; avoids JSON float serialization |
     | `tfs-rest` (JSON) | 8000 | **~2,725 ms** (CPU) | 16× slower due to serializing 1.23M floats as JSON text |
     | `grpc` (optional) | 9000 | Similar to binary REST | Requires `pip install 'tritonclient[grpc]'` |
   - On an Intel iGPU/Arc (`/dev/dri` with `target_device: GPU`), inference time drops significantly (typically <15 ms for YOLO26n).

## Quick Start

### 1. Install Dependencies

```bash
cd experimental/ovms_yolo26n
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Export YOLO26n for OVMS

```bash
# Default: ONNX opset 12, end-to-end (1, 300, 6) — compatible with openvino/model_server:2023.0-gpu
python export_model.py

# Alternative (for OVMS 2024+ / 2026+): native OpenVINO IR in FP16 for Intel GPU
python export_model.py --format openvino --half
```

This writes `models/yolo26n/1/yolo26n.onnx` (or `.xml`/`.bin`).

### 3. Start OpenVINO Model Server

**On-device with Intel GPU (`/dev/dri`):**

```bash
# Optional: check your host's render group ID (defaults to 104)
stat -c '%g' /dev/dri/renderD128

UID=$(id -u) GID=$(id -g) docker compose up -d
```

**CPU-only fallback (no `/dev/dri`):**

```bash
UID=$(id -u) GID=$(id -g) docker compose -f docker-compose.yml -f docker-compose.cpu.yml up -d
```

### 4. Verify & Run Person Detection

```bash
# Health check + model metadata
python client.py --health

# Single image person detection
python client.py --image path/to/frame.jpg --output outputs/detected.jpg

# Latency benchmark (20 runs)
python client.py --image path/to/frame.jpg --benchmark 20

# Live drone RTSP stream or webcam
python client.py --source rtsp://192.168.1.1:554/stream1 --max-frames 100
```

## Running Unit Tests

```bash
pytest -v
```

## Files

- `docker-compose.yml` — EdgeX `edgex-network` + `openvino/model_server:2023.0-gpu` setup with `/dev/dri` and `group_add: 104`.
- `docker-compose.cpu.yml` — CPU-only override for hosts without `/dev/dri`.
- `models/config.json` — OVMS model config targeting `GPU` with `PERFORMANCE_HINT: LATENCY`.
- `models/config.cpu.json` — OVMS model config targeting `CPU`.
- `export_model.py` — Exports `yolo26n.pt` into OVMS versioned layout (`models/yolo26n/1/`).
- `detector.py` — Reusable `OvmsYolo26PersonDetector` (ready to drop into `backend/plugins/follow/` as a remote/on-device replacement for local PyTorch `YOLO("yolov10n.pt")`).
- `client.py` — CLI for health checks, single-image detection, video/RTSP streams, and benchmarking.
- `tests/test_detector.py` — Unit tests for letterbox preprocessing, `(1, 300, 6)` end-to-end decoding, `(1, 84, 8400)` NMS fallback, and person-only filtering.
