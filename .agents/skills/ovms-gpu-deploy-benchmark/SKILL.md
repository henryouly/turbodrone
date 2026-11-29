---
name: ovms-gpu-deploy-benchmark
description: >-
  Convert, deploy, and benchmark YOLO or vision models on the GPU-backed
  OpenVINO Model Server (openvino/model_server:2023.0-gpu at 192.168.20.210,
  Intel UHD Graphics 600). Use when exporting OpenVINO 2023.0-compatible IR
  (opset <= 11), hot-deploying new model versions, or benchmarking OVMS wire
  and I/O formats (kserve-rest-jpeg, kserve-grpc-deflate, kserve-rest-bin-bin).
---

# OVMS 2023.0-GPU Model Conversion, Deployment & Benchmarking

## Target Environment Constraints
- **Server**: `root@192.168.20.210` (`nvr`), container `openvino` (`openvino/model_server:2023.0-gpu`, OpenVINO `2023.0.0`, max `opset11`), REST `:8000`, gRPC `:9000`.
- **GPU**: Intel GeminiLake UHD Graphics 600 (Gen9.5). Do **not** upgrade OVMS to `2025+`/`2026+` without verifying Gen9.5 Intel Neo driver support.
- **Disk**: Limited free space (~4.6 GB). Run all PyTorch/OpenVINO conversion locally; upload only final model files (~5–10 MB).

## 1. Export Clean ONNX Opset 12 Source (No `TopK` Head)
- OVMS `2023.0-gpu` chokes (~8.4 s/frame) and corrupts outputs on Ultralytics' embedded end-to-end `TopK`/`GatherElements` head on UHD 600.
- For YOLO models, disable the end-to-end head before exporting (`head.export = True; head.end2end = False`) at `imgsz=320`, `opset=12`, `FP32` → `(1, 3, 320, 320)` → `(1, 84, 2100)`.

## 2. Convert to OpenVINO 2023.0 IR v11 (`opset <= 11`)
- Modern `openvino` (`2024+`/`2026+`) emits `opset14` nodes rejected by OVMS `2023.0`.
- Use an isolated local Python 3.10 venv (`uv venv --python 3.10`) with `openvino==2023.0.2`, `openvino-dev==2023.0.2`, and `numpy<2`.
- Run `experimental/ovms_yolo26n/export_ir_2023.py`:
  - Fuses `NHWC UINT8` BGR `PrePostProcessor` (`BGR→RGB`, `/255.0`, `NHWC→NCHW`) into the IR.
  - Compresses weights to `FP16` while keeping `FP32` output (bypasses OVMS `2023.0` REST `FP16` rejection and unlocks `kserve-rest-jpeg`).
  - Slices output to person-only `(1, 5, 2100)` (`41 KB` vs `344.5 KB`) by default.
  - Automatically asserts `<net version="11">` with all layer opsets `<= opset11` and runs a local CPU sanity check on `bus.jpg`.

## 3. Safe Atomic Hot-Deploy to OVMS
1. If editing `/root/model-server/models/config.json`, back it up first (`cp config.json config.json.bak.<label>`). Ensure each model in `model_config_list` is its own `{ "config": { ... } }` object (no duplicate `"config"` keys).
2. Stage multi-file IR uploads in `/root/model-server/tmp_<label>/` via `scp`, then atomically `mv` into `/root/model-server/models/<model>/<next_version>`.
3. Wait ~20–25s for Intel UHD 600 GPU compilation, then verify `/v1/config` and `/v2/models/<model>` show `state: AVAILABLE`.

## 4. Benchmark & Verify
- Run `experimental/ovms_yolov8n/client.py`:
  - **Best protocol for `NHWC UINT8` + `FP32`-output IR**: `kserve-rest-jpeg` (~48 ms / 20–21 FPS, `41 KB` pre-letterboxed JPEG upload).
  - **Best protocol for `FP16` ONNX**: `kserve-grpc-deflate` on port `9000` (OVMS `2023.0` REST rejects `FP16` with HTTP 400).
- Visually inspect annotated detections on `bus.jpg` / `zidane.jpg` and run `pytest -v`.
- Reference: `docs/research/ovms_gpu_person_detection_benchmark.md`.
