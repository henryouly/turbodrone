# On-Device Monocular Metric Depth Estimation Experiment (OVMS `2023.0-gpu`)

Research experiment for running **Ultralytics YOLO26n-depth** (monocular metric depth estimation in **meters**) on [OpenVINO Model Server](https://github.com/openvinotoolkit/model_server) (`openvino/model_server:2023.0-gpu`), paired with **YOLO26n person detection** for:
- **Per-person metric distance (`meters`)** — replaces bounding-box-width heuristics in `FollowController` with real distance estimates.
- **3-Zone forward obstacle clearance (`LEFT / CENTER / RIGHT`)** — classifies each corridor as `CLEAR`, `CAUTION`, or `BLOCKED` and outputs a navigation hint (`CLEAR_AHEAD`, `STEER_LEFT`, `STEER_RIGHT`, `HOLD_OR_REVERSE`).

## Models Served (`models/config.json`)

| OVMS Model | Format | Input → Output | Footprint |
|---|---|---|---|
| `yolo26n_depth` | ONNX opset 12 (`yolo26n-depth.pt`) | `images [1,3,512,512]` → `output0 [1,1,512,512]` (meters) | 19.8 MB |
| `yolo26n` | ONNX opset 12 (`yolo26n.pt`, `nms=True`) | `images [1,3,640,640]` → `output0 [1,300,6]` | 9.5 MB |

## Quick Start

```bash
cd experimental/ovms_depth
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 1. Export models to ONNX opset 12 (OVMS 2023.0-gpu compatible)
python export_models.py --depth-imgsz 512

# 2. Start OVMS (Intel GPU via /dev/dri)
UID=$(id -u) GID=$(id -g) docker compose up -d
# Or CPU-only fallback:
# UID=$(id -u) GID=$(id -g) docker compose -f docker-compose.yml -f docker-compose.cpu.yml up -d

# 3. Verify health, run fused depth + person distance, and benchmark
python cli.py health
python cli.py fuse --image path/to/frame.jpg --output outputs/fused.jpg
python cli.py compare-pytorch --image path/to/frame.jpg
python cli.py benchmark --image path/to/frame.jpg --runs 15 --with-person
```

## Unit Tests

```bash
pytest -v
```
