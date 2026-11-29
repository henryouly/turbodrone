# GPU YOLOv8n Person Detection & I/O Benchmark for OVMS (`192.168.20.210`)

Client and benchmark suite for running COCO `person` detection against the live GPU-backed OpenVINO Model Server (`openvino/model_server:2023.0-gpu` on Intel UHD Graphics 600) at `192.168.20.210`, serving `yolov8n` (`FP16`, `(1, 3, 320, 320)` → `(1, 84, 2100)`).

## Quick Start

### 1. Install Dependencies

```bash
cd experimental/ovms_yolov8n
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Verify Server Health & Metadata

```bash
python client.py --host 192.168.20.210 --health
```

### 3. Run Person Detection (Default: `kserve-grpc`)

```bash
python client.py --image path/to/frame.jpg --output outputs/detected.jpg
```

### 4. Benchmark All Input / Output Formats

```bash
python client.py --image path/to/frame.jpg --benchmark-all 20 --warmup 5
```

### 5. Run Unit Tests

```bash
PYTHONPATH=. pytest -v
```

## Summary of Findings

See [PROOF_OF_WORK.md](PROOF_OF_WORK.md) for full annotated images, JSON outputs, and detailed latency breakdowns:

- **Best format**: `kserve-grpc-deflate` (port `9000`, raw binary `FP16`) — **140.99 ms mean / 136.09 ms p50 (7.1 FPS)**, followed closely by uncompressed `kserve-grpc` (**144.25 ms mean, 6.9 FPS**).
- **OVMS 2023.0 REST limitation**: All REST endpoints (`:8000`, both KServe v2 and TFS v1, binary and JSON) reject `FP16` tensors with `HTTP 400: Unsupported data precision detected`, making KServe v2 gRPC (`:9000`) required for this deployment.

## Files

- `detector.py` — `OvmsYolov8PersonDetector` with auto-metadata detection, `FP16` letterbox preprocessing, YOLOv8 `(1, 84, 2100)` NMS decoding, and 10 wire/I/O format implementations with per-stage timing and payload byte accounting.
- `client.py` — CLI for `--health`, single-image detection (`--image` / `--output`), single-protocol `--benchmark`, and full-matrix `--benchmark-all`.
- `tests/test_detector.py` — Unit tests for `FP16` 320×320 letterboxing, `(1, 84, 2100)` person filtering + NMS, and KServe binary framing.
- `PROOF_OF_WORK.md` — Verified live GPU detections, benchmark table, and engineering findings.
