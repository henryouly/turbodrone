# OVMS GPU Person Detection Benchmark & Engineering Learnings (`192.168.20.210`)

This document summarizes the live deployment investigation, input/output format benchmarks, model format optimizations, and engineering learnings from running person detection on the on-device Intel GPU OpenVINO Model Server (`192.168.20.210`).

---

## 1. Server & Deployment Environment

| Component | Details |
|---|---|
| **Host** | `192.168.20.210` (`nvr`), Ubuntu Linux `5.15.0-144-generic` x86_64, 2 vCPUs (KVM) |
| **GPU** | `Intel Corporation GeminiLake [UHD Graphics 600]` (Gen9.5, 12 EUs), passed through via `/dev/dri` (`group_add: [104]`) |
| **Container** | `openvino` running `openvino/model_server:2023.0-gpu` (OpenVINO backend `2023.0.0.10926`, max `opset11`) |
| **Compose & Config** | `/root/model-server/docker-compose.yaml`, `/root/model-server/models/config.json` → `/models/config.json` |
| **Ports** | `8000` (REST: KServe v2 & TFS v1), `9000` (gRPC: KServe v2 & TFS v1) |
| **Disk Constraint** | `12 GB` root volume (`~4.6 GB` free) — conversion tooling kept off-server on local workstation |

---

## 2. Head-to-Head Final Benchmark (Latest GPU Models, `kserve-rest-jpeg`)

Measured back-to-back on `bus.jpg` (`810×1080`), 20 timed runs after 5 warmup iterations, all three latest model versions loaded concurrently on `target_device: GPU`:

| Model | Version | Format | Req / Resp KB | Pre (ms) | Ser (ms) | Net+GPU (ms) | Deser (ms) | Post (ms) | E2E Mean (ms) | p50 / p95 (ms) | FPS | Persons (`bus.jpg`) |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|---:|---|
| **`yolov8n`** | v2 | OpenVINO IR v11 (`U8` NHWC, person-only) | 41.0 / 41.3 | 0.90 | 1.18 | **44.36** | 0.13 | 0.95 | **47.52** | 45.55 / 58.90 | **21.0** | 4 (`0.84`, `0.74`, `0.67`, `0.25`) |
| **`yolo26n`** | v4 | OpenVINO IR v11 (`U8` NHWC, person-only) | 41.0 / 41.3 | 0.87 | 1.16 | 45.23 | 0.14 | 0.93 | **48.32** | 47.58 / 57.92 | **20.7** | **4** (`0.83`, `0.77`, `0.75`, `0.39`) |
| **`mobilenet`** | v1 | OpenVINO IR v11 (`U8` NHWC, SSD) | 46.8 / 3.0 | 0.95 | 1.47 | 53.72 | 0.10 | 0.17 | 56.41 | **40.35** / 162.61 | 17.7 | 3 (`0.99`, `0.71`, `0.40`) |

**Recommendation**: **`yolo26n` v4 OpenVINO IR over `kserve-rest-jpeg`** is the best overall choice — virtually tied with `yolov8n` v2 IR in latency (`48.32 ms` vs `47.52 ms`, **20.7 FPS**, tight `57.9 ms` p95), faster on mean latency than `mobilenet` (`56.41 ms`), and delivers the highest detection confidence on the partially occluded 4th person (`0.39` vs `0.25` for `yolov8n`, missed by `mobilenet`).

---

## 3. Wire Protocol & I/O Format Benchmark (`yolov8n` v1 FP16 ONNX Baseline)

Before converting to OpenVINO IR, we tested 10 wire/I/O combinations against the original `yolov8n` v1 ONNX model (`(1, 3, 320, 320)` `FP16` → `(1, 84, 2100)` `FP16`):

| Format / Protocol | Port | Input Dtype | Status | Req / Resp KB | Net+GPU (ms) | E2E Mean (ms) | p50 / p95 (ms) | FPS |
|---|---:|---|---|---:|---:|---:|---|---:|
| **`kserve-grpc-deflate`** | 9000 | FP16 | **OK** | 600.0 / 344.5 | **136.34** | **140.99** | **136.09 / 157.61** | **7.1** |
| `kserve-grpc` | 9000 | FP16 | **OK** | 600.0 / 344.5 | 138.24 | 144.25 | 148.45 / 164.34 | 6.9 |
| `kserve-grpc-gzip` | 9000 | FP16 | **OK** | 600.0 / 344.5 | 141.17 | 146.05 | 144.54 / 178.45 | 6.8 |
| `kserve-rest-bin-bin` / `bin-json` / `json-bin` / `json-json` | 8000 | FP16 | UNSUPPORTED | - | - | - | `HTTP 400: Unsupported data precision detected` | - |
| `tfs-rest-inputs` / `tfs-rest-instances` | 8000 | FP16 | UNSUPPORTED | - | - | - | `HTTP 400: Unsupported data precision detected` | - |
| `kserve-rest-jpeg` | 8000 | BYTES | UNSUPPORTED | - | - | - | `HTTP 400: Invalid number of channels in binary input` | - |
| `kserve-rest-bin-bin` | 8000 | FP32 | UNSUPPORTED | - | - | - | `HTTP 400: Expected: FP16; Actual: FP32` | - |

---

## 4. Full Optimization Progression (0.1 FPS → 21.0 FPS)

Every optimization step was measured on the same `bus.jpg` image (20 runs + 5 warmup) on Intel UHD Graphics 600:

| Stage / Model | Format & Precision | Protocol | Input → Output | Req / Resp KB | E2E Mean (ms) | FPS | Persons | What Changed |
|---|---|---|---|---:|---:|---:|---:|---|
| `yolo26n` v1 | ONNX opset 12 (`FP32` end2end) | `kserve-grpc-deflate` | `(1,3,640,640)` FP32 → `(1,300,6)` FP32 | 4800.0 / 7.0 | 8437.09 | 0.1 | 0 | Baseline; OVMS 2023.0 GPU plugin choked & corrupted output on `TopK`/`GatherElements` |
| `yolo26n` v2 | ONNX opset 12 (`FP16` raw) | `kserve-grpc-deflate` | `(1,3,320,320)` FP16 → `(1,84,2100)` FP16 | 600.0 / 344.5 | 154.36 | 6.5 | 4 | Disabled `end2end` head (`TopK`), resized to `320×320`, full `FP16` (**55× speedup**) |
| `yolov8n` v1 | ONNX (`FP16` raw) | `kserve-grpc-deflate` | `(1,3,320,320)` FP16 → `(1,84,2100)` FP16 | 600.0 / 344.5 | 140.99 | 7.1 | 3 | Original server model baseline |
| `yolo26n` v3 | ONNX opset 12 (`U8`→`FP16` raw) | `kserve-grpc-deflate` | `(1,3,320,320)` UINT8 → `(1,84,2100)` FP16 | 300.0 / 344.5 | 121.95 | 8.2 | 4 | Prepended on-graph `Cast(U8→FP16) + Mul(1/255)`; halved upload & 3× faster preprocess |
| `mobilenet` v1 | OpenVINO IR v11 (`U8` NHWC) | `kserve-grpc-deflate` | `(1,300,300,3)` UINT8 → `(1,1,100,7)` FP32 | 263.7 / 2.7 | 68.08 | 14.7 | 3 | Fixed `config.json` duplicate key so OVMS loads `mobilenet` |
| `yolo26n` v4 | OpenVINO IR v11 (`U8` NHWC, person-only) | `kserve-grpc-deflate` | `(1,320,320,3)` UINT8 → `(1,5,2100)` FP32 | 300.0 / 41.0 | 70.92 | 14.1 | 4 | Converted with OpenVINO `2023.0.2`, fused `PrePostProcessor`, sliced output to person-only (**8.4× smaller response**) |
| `yolo26n` v4 | OpenVINO IR v11 (`U8` NHWC, person-only) | **`kserve-rest-jpeg`** | `BYTES` JPEG → `(1,5,2100)` FP32 | **41.0 / 41.3** | **48.32** | **20.7** | **4** | Unlocked binary JPEG input (`41 KB` upload vs `300 KB` raw tensor) |
| `yolov8n` v2 | OpenVINO IR v11 (`U8` NHWC, person-only) | **`kserve-rest-jpeg`** | `BYTES` JPEG → `(1,5,2100)` FP32 | **41.0 / 41.3** | **47.52** | **21.0** | **4** | Applied identical IR + person-only slice + JPEG pipeline to `yolov8n` (**2.97× faster** than v1) |

---

## 5. Key Engineering Learnings

1. **OVMS `2023.0-gpu` REST API Cannot Serve `FP16` I/O Tensors**:
   - All REST endpoints on `:8000` (KServe v2 binary/JSON and TFS v1 `inputs`/`instances`) reject `FP16` tensors with `HTTP 400: Unsupported data precision detected`, while sending `FP32` fails precision validation.
   - **Fix**: Either use **KServe v2 gRPC (`:9000`)** for `FP16` models, or expose **`UINT8` input + `FP32` output** (while keeping internal weights compressed to `FP16` inside OpenVINO IR), which unlocks both REST binary and binary JPEG.

2. **Watch for Duplicate Keys in OVMS `config.json`**:
   - Originally, `/root/model-server/models/config.json` placed both `"config"` blocks inside the same JSON object in `model_config_list`. RapidJSON kept only the first `"config"` (`yolov8n`) and silently ignored `mobilenet`. Separating them into distinct objects `{ "config": ... }, { "config": ... }` immediately enabled concurrent serving of `yolov8n`, `yolo26n`, and `mobilenet`.

3. **OpenVINO `2023.0` GPU Plugin (`UHD 600`) Chokes on End-to-End `TopK`/`GatherElements`**:
   - `yolo26n` exported with Ultralytics' default end-to-end `(1, 300, 6)` head ran at **8.4 s/frame** on Intel GeminiLake UHD 600 and produced corrupted outputs (duplicating `y2` into the confidence column).
   - Setting `head.export = True; head.end2end = False` during PyTorch ONNX export eliminates `TopK`/`GatherElements`, restoring accuracy and cutting latency by **55×**.

4. **Converting to OpenVINO IR for OVMS `2023.0-gpu` Requires OpenVINO `2023.0.x`**:
   - Modern OpenVINO (`2024+`/`2026+`) emits `opset14` layers (`MaxPool`) rejected by OVMS `2023.0`.
   - Using an isolated local Python 3.10 venv with `openvino==2023.0.2` + `openvino-dev==2023.0.2` (`export_ir_2023.py`) produces IR v11 strictly using `opset <= 11` without touching the server's limited disk or risking legacy Gen9.5 GPU driver breakage from upgrading OVMS.

5. **Payload Size Dominates LAN Inference Latency — Three Levers Gave a ~3× Speedup**:
   - **Input dtype (`FP16` → `UINT8` → `JPEG BYTES`)**: `600 KB` → `300 KB` → **`41 KB`** (`14.6×` smaller upload), with `BGR→RGB`, `/255.0`, and `NHWC→NCHW` fused on-GPU via `PrePostProcessor`.
   - **Person-only output slice (`(1, 84, 2100)` → `(1, 5, 2100)`)**: `344.5 KB` → **`41.0 KB`** (`8.4×` smaller response) using a single `opset11.slice` node with zero `TopK` overhead.
   - **Pre-letterboxing before JPEG encode**: Encoding the `320×320` letterboxed frame (instead of full `810×1080`) keeps JPEG payloads at `~41 KB` and preserves exact aspect ratio for box unscaling.

6. **Hot-Reloading New Versions Safely**:
   - OVMS polls `/models/<name>/` every second. Uploading `.xml` + `.bin` to a staging directory and atomically `mv`-ing into `/models/<name>/<next_version>` avoids partial-read errors and promotes the new version with zero container restarts or downtime to other models.

---

## 6. Related Files & Tools

- [export_ir_2023.py](../../experimental/ovms_yolo26n/export_ir_2023.py) — Converts raw ONNX opset 12 YOLO models into OpenVINO `2023.0` IR v11 (`NHWC UINT8` BGR `PrePostProcessor`, `FP16` weights, person-only `(1, 5, 2100)` `FP32` output) with automatic opset verification.
- [experimental/ovms_yolov8n/detector.py](../../experimental/ovms_yolov8n/detector.py) — Multi-protocol OVMS client supporting `kserve-rest-jpeg`, `kserve-rest-bin-bin`, `kserve-grpc`, `kserve-grpc-deflate`, `kserve-grpc-gzip`, TFS v1 REST, YOLO `(1, 84, N)` / `(1, 5, N)` / `(1, 300, 6)`, and SSD `(1, 1, 100, 7)`.
- [experimental/ovms_yolov8n/client.py](../../experimental/ovms_yolov8n/client.py) — CLI for `--health`, single-image detection, single-protocol `--benchmark`, and full-matrix `--benchmark-all`.
- [experimental/ovms_yolov8n/PROOF_OF_WORK.md](../../experimental/ovms_yolov8n/PROOF_OF_WORK.md) — Annotated visual proof-of-work images and raw server outputs.
