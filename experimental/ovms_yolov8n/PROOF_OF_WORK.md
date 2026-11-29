# Proof of Work — GPU YOLOv8n Person Detection & I/O Format Benchmark on OVMS (`192.168.20.210`)

## 1. Visual Verification (Live OVMS GPU Inference Output)

Both images below were produced end-to-end by running [`client.py`](client.py) over KServe v2 gRPC (`192.168.20.210:9000`) against the live `openvino/model_server:2023.0-gpu` Docker container serving `/models/yolov8n/1/yolov8n.onnx` (`FP16`, `(1, 3, 320, 320)` → `(1, 84, 2100)` on Intel UHD Graphics 600), filtered to COCO `person` (class `0`).

| `bus.jpg` — 3 persons detected (`0.85`, `0.76`, `0.69`); bus filtered out | `zidane.jpg` — 2 persons detected (`0.83`, `0.80`); ties filtered out |
|---|---|
| ![bus.jpg detections](docs/bus_detected.jpg) | ![zidane.jpg detections](docs/zidane_detected.jpg) |

---

## 2. Target Server & Container Verification (`192.168.20.210`)

- **Host**: `nvr` (`192.168.20.210`), Linux `5.15.0-144-generic` x86_64, 2 vCPUs (KVM)
- **GPU**: `Intel Corporation GeminiLake [UHD Graphics 600]` passed through via `/dev/dri` (`group_add: [104]`)
- **Docker Container**: `openvino` running `openvino/model_server:2023.0-gpu`
- **Compose File**: `/root/model-server/docker-compose.yaml`
- **Model Config**: `/root/model-server/models/config.json` → mounted at `/models/config.json`
- **Active Model**: `/root/model-server/models/yolov8n/1/yolov8n.onnx` (6.4 MB, ONNX `FP16`, `target_device: GPU`, `PERFORMANCE_HINT: LATENCY`, 1 OpenVINO stream)

### `python client.py --health`
```json
{
  "ready": true,
  "config": {
    "yolov8n": {
      "model_version_status": [
        {
          "version": "1",
          "state": "AVAILABLE",
          "status": {
            "error_code": "OK",
            "error_message": "OK"
          }
        }
      ]
    }
  },
  "metadata": {
    "name": "yolov8n",
    "versions": ["1"],
    "platform": "OpenVINO",
    "inputs": [
      { "name": "images", "datatype": "FP16", "shape": [1, 3, 320, 320] }
    ],
    "outputs": [
      { "name": "output0", "datatype": "FP16", "shape": [1, 84, 2100] }
    ]
  }
}
```

### `python client.py --image assets/bus.jpg` (`kserve-grpc`, FP16)
```json
{
  "image": "assets/bus.jpg",
  "host": "192.168.20.210",
  "model": "yolov8n",
  "protocol": "kserve-grpc",
  "input_dtype": "FP16",
  "input_size": 320,
  "payload_bytes": {
    "request": 614400,
    "response": 352800
  },
  "timings_ms": {
    "preprocess": 3.75,
    "serialize": 0.34,
    "roundtrip_gpu": 192.88,
    "deserialize": 0.17,
    "postprocess": 13.22,
    "total": 210.36
  },
  "detections": [
    { "x1": 47.72,  "y1": 393.4,  "x2": 231.13, "y2": 900.91, "confidence": 0.8481, "class_id": 0, "label": "person" },
    { "x1": 220.11, "y1": 402.47, "x2": 348.57, "y2": 853.88, "confidence": 0.7598, "class_id": 0, "label": "person" },
    { "x1": 669.94, "y1": 415.34, "x2": 810.0,  "y2": 872.23, "confidence": 0.688,  "class_id": 0, "label": "person" }
  ]
}
```

---

## 3. Input / Output Format & Wire Protocol Benchmark (`bus.jpg`, 20 runs, 5 warmup)

Command:
```bash
.venv/bin/python client.py --image assets/bus.jpg --benchmark-all 20 --warmup 5
```

| Format / Protocol | Port | Input / Output | Dtype | Status | Req KB | Resp KB | Pre (ms) | Ser (ms) | Net+GPU (ms) | Deser (ms) | Post (ms) | E2E Mean (ms) | p50 / p95 (ms) | FPS | Persons |
|---|---:|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|
| **`kserve-grpc-deflate`** | 9000 | Binary `raw_contents` (deflate) | FP16 | **OK** | 600.0 | 344.5 | 2.52 | 0.14 | **136.34** | 0.12 | 1.86 | **140.99** | **136.09 / 157.61** | **7.1** | 3 |
| `kserve-grpc` | 9000 | Binary `raw_contents` (uncompressed) | FP16 | **OK** | 600.0 | 344.5 | 3.25 | 0.17 | 138.24 | 0.14 | 2.45 | 144.25 | 148.45 / 164.34 | 6.9 | 3 |
| `kserve-grpc-gzip` | 9000 | Binary `raw_contents` (gzip) | FP16 | **OK** | 600.0 | 344.5 | 2.74 | 0.15 | 141.17 | 0.12 | 1.86 | 146.05 | 144.54 / 178.45 | 6.8 | 3 |
| `kserve-rest-bin-bin` | 8000 | Binary in / Binary out | FP16 | UNSUPPORTED | - | - | - | - | - | - | - | - | `HTTP 400: Unsupported data precision detected` | - | - |
| `kserve-rest-bin-json` | 8000 | Binary in / JSON out | FP16 | UNSUPPORTED | - | - | - | - | - | - | - | - | `HTTP 400: Unsupported data precision detected` | - | - |
| `kserve-rest-json-bin` | 8000 | JSON in / Binary out | FP16 | UNSUPPORTED | - | - | - | - | - | - | - | - | `HTTP 400: Unsupported data precision detected` | - | - |
| `kserve-rest-json-json` | 8000 | JSON in / JSON out | FP16 | UNSUPPORTED | - | - | - | - | - | - | - | - | `HTTP 400: Unsupported data precision detected` | - | - |
| `tfs-rest-inputs` | 8000 | TFS v1 JSON `inputs` | FP16 | UNSUPPORTED | - | - | - | - | - | - | - | - | `HTTP 400: Unsupported data precision detected` | - | - |
| `tfs-rest-instances` | 8000 | TFS v1 JSON `instances` | FP16 | UNSUPPORTED | - | - | - | - | - | - | - | - | `HTTP 400: Unsupported data precision detected` | - | - |
| `kserve-rest-jpeg` | 8000 | Binary JPEG `BYTES` | BYTES | UNSUPPORTED | - | - | - | - | - | - | - | - | `HTTP 400: Invalid number of channels in binary input` | - | - |
| `kserve-rest-bin-bin` | 8000 | Binary in / Binary out | FP32 | UNSUPPORTED | - | - | - | - | - | - | - | - | `HTTP 400: Invalid input precision - Expected: FP16; Actual: FP32` | - | - |

---

## 4. Key Engineering Findings

1. **OVMS `2023.0-gpu` REST API (`:8000`) Cannot Serve `FP16` Models**:
   - Every REST endpoint (KServe v2 binary, KServe v2 JSON, TFS v1 `inputs`, TFS v1 `instances`) rejects `FP16` inputs with `HTTP 400: Could not parse input content. Unsupported data precision detected`.
   - Sending `FP32` instead fails with `HTTP 400: Invalid input precision - Expected: FP16; Actual: FP32`.
   - **Takeaway**: For this `FP16` model on OVMS `2023.0-gpu`, **KServe v2 gRPC (`:9000`) with raw binary `FP16` tensors is the only working and most efficient transport.**

2. **Most Efficient Format: `kserve-grpc-deflate` (7.1 FPS, 136.1 ms p50) / `kserve-grpc` (6.9 FPS, 148.5 ms p50)**:
   - Client-side overhead is negligible: preprocessing `~2.5 ms`, gRPC serialization `0.14 ms`, deserialization `0.12 ms`, and YOLOv8 `(1, 84, 2100)` NMS postprocessing `~1.9 ms` (<5 ms total client CPU).
   - Over 96% of end-to-end latency (`~136–141 ms`) is the LAN transfer of `944.5 KB` (`600 KB` FP16 input + `344.5 KB` FP16 output) plus inference on the 12-EU Intel GeminiLake UHD Graphics 600 iGPU.
   - `deflate` compression gives a modest ~2–3% latency improvement over uncompressed gRPC and ~3.5% over `gzip`.

3. **Why Binary JPEG Input (`kserve-rest-jpeg`) Failed — and How to Unlock It**:
   - OVMS actually attempted to decode the JPEG input, but returned `Invalid number of channels in binary input` because `yolov8n.onnx` has `NCHW` input `(1, 3, 320, 320)` without a `layout: "NHWC:NCHW"` override in `config.json`.
   - Adding `"layout": "NHWC:NCHW"` (or exporting an `FP32`/end-to-end `(1, 300, 6)` model) would enable REST clients and shrink output payload from `344.5 KB` to `7.2 KB`.

---

## 5. Head-to-Head Latest GPU Models (`kserve-rest-jpeg`, `bus.jpg`, 20 runs, 5 warmup)

All three latest versions running concurrently on `192.168.20.210` (`target_device: GPU`, Intel GeminiLake UHD Graphics 600), benchmarked back-to-back with `kserve-rest-jpeg`:

| Model | Version | Format | Req / Resp KB | Pre (ms) | Ser (ms) | Net+GPU (ms) | Deser (ms) | Post (ms) | E2E Mean (ms) | p50 / p95 (ms) | FPS | Persons (`bus.jpg`) |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|---:|---|
| **`yolov8n`** | v2 | OpenVINO IR v11 (`U8` NHWC, person-only) | 41.0 / 41.3 | 0.90 | 1.18 | **44.36** | 0.13 | 0.95 | **47.52** | 45.55 / 58.90 | **21.0** | 4 (`0.84`, `0.74`, `0.67`, `0.25`) |
| **`yolo26n`** | v4 | OpenVINO IR v11 (`U8` NHWC, person-only) | 41.0 / 41.3 | 0.87 | 1.16 | 45.23 | 0.14 | 0.93 | **48.32** | 47.58 / 57.92 | **20.7** | **4** (`0.83`, `0.77`, `0.75`, `0.39`) |
| **`mobilenet`** | v1 | OpenVINO IR v11 (`U8` NHWC, SSD) | 46.8 / 3.0 | 0.95 | 1.47 | 53.72 | 0.10 | 0.17 | 56.41 | **40.35** / 162.61 | 17.7 | 3 (`0.99`, `0.71`, `0.40`) |

### Full Optimization Progression (Previous Versions & Protocols)

| Model | Format & Precision | Protocol | Input → Output | Req / Resp KB | Pre (ms) | Net+GPU (ms) | Post (ms) | E2E Mean (ms) | p50 / p95 (ms) | FPS | Persons (`bus.jpg`) |
|---|---|---|---|---:|---:|---:|---:|---:|---|---:|---|
| **`yolo26n` v4 IR** | OpenVINO IR v11 (`U8` NHWC, person-only) | **`kserve-rest-jpeg`** | `BYTES` JPEG → `(1,5,2100)` FP32 | **41.0 / 41.3** | 0.93 | **46.55** | 1.07 | **50.21** | **49.93 / 58.60** | **19.9** | **4** (`0.83`, `0.77`, `0.75`, `0.39`) |
| **`mobilenet` v1** | OpenVINO IR v11 (`U8` NHWC) | `kserve-grpc-deflate` | `(1,300,300,3)` UINT8 → `(1,1,100,7)` FP32 | 263.7 / 2.7 | **0.78** | 66.99 | **0.12** | 68.08 | 65.58 / 82.58 | 14.7 | 3 (`0.99`, `0.71`, `0.40`) |
| **`yolo26n` v4 IR** | OpenVINO IR v11 (`U8` NHWC, person-only) | `kserve-grpc-deflate` | `(1,320,320,3)` UINT8 → `(1,5,2100)` FP32 | 300.0 / 41.0 | 0.79 | 68.96 | 0.94 | 70.92 | 67.16 / 89.73 | 14.1 | **4** (`0.83`, `0.77`, `0.75`, `0.39`) |
| **`yolov8n` v2 IR** | OpenVINO IR v11 (`U8` NHWC, person-only) | **`kserve-rest-jpeg`** | `BYTES` JPEG → `(1,5,2100)` FP32 | **41.0 / 41.3** | 0.92 | 72.30 | 1.05 | **75.71** | 70.42 / 102.58 | **13.2** | 4 (`0.84`, `0.74`, `0.67`, `0.25`) |
| `yolo26n` v4 IR | OpenVINO IR v11 (`U8` NHWC, person-only) | `kserve-grpc` | `(1,320,320,3)` UINT8 → `(1,5,2100)` FP32 | 300.0 / 41.0 | 0.92 | 79.11 | 1.08 | 81.34 | 74.71 / 112.81 | 12.3 | 4 |
| `yolo26n` v4 IR | OpenVINO IR v11 (`U8` NHWC, person-only) | `kserve-rest-bin-bin` | `(1,320,320,3)` UINT8 → `(1,5,2100)` FP32 | 300.2 / 41.3 | 0.79 | 81.60 | 0.93 | 83.59 | 83.44 / 101.24 | 12.0 | 4 |
| `yolov8n` v2 IR | OpenVINO IR v11 (`U8` NHWC, person-only) | `kserve-grpc` | `(1,320,320,3)` UINT8 → `(1,5,2100)` FP32 | 300.0 / 41.0 | 0.93 | 82.28 | 1.09 | 84.58 | 73.33 / 125.18 | 11.8 | 3 |
| `yolov8n` v2 IR | OpenVINO IR v11 (`U8` NHWC, person-only) | `kserve-rest-bin-bin` | `(1,320,320,3)` UINT8 → `(1,5,2100)` FP32 | 300.2 / 41.3 | 1.16 | 86.18 | 1.13 | 88.87 | 84.95 / 111.47 | 11.3 | 3 |
| `yolov8n` v2 IR | OpenVINO IR v11 (`U8` NHWC, person-only) | `kserve-grpc-deflate` | `(1,320,320,3)` UINT8 → `(1,5,2100)` FP32 | 300.0 / 41.0 | 0.78 | 93.05 | 0.83 | 94.87 | 75.07 / 172.47 | 10.5 | 3 |
| `yolo26n` v3 | ONNX opset 12 (`U8`→`FP16` raw) | `kserve-grpc-deflate` | `(1,3,320,320)` UINT8 → `(1,84,2100)` FP16 | 300.0 / 344.5 | 1.04 | 118.69 | 1.96 | 121.95 | 116.96 / 150.31 | 8.2 | 4 |
| `yolov8n` v1 | ONNX (`FP16` raw) | `kserve-grpc-deflate` | `(1,3,320,320)` FP16 → `(1,84,2100)` FP16 | 600.0 / 344.5 | 2.52 | 136.34 | 1.86 | 140.99 | 136.09 / 157.61 | 7.1 | 3 (`0.85`, `0.76`, `0.69`) |
| `yolo26n` v2 | ONNX opset 12 (`FP16` raw) | `kserve-grpc-deflate` | `(1,3,320,320)` FP16 → `(1,84,2100)` FP16 | 600.0 / 344.5 | 3.15 | 148.62 | 2.31 | 154.36 | 157.44 / 180.99 | 6.5 | 4 |
| `yolo26n` v1 | ONNX opset 12 (`FP32` end2end) | `kserve-grpc-deflate` | `(1,3,640,640)` FP32 → `(1,300,6)` FP32 | 4800.0 / 7.0 | 3.95 | 8432.15 | 0.28 | 8437.09 | 8449.30 / 8609.17 | 0.1 | 0 *(OVMS 2023.0 GPU bug)* |

---

## 6. Unit Tests (`pytest -v`)

```text
turbodrone/experimental/ovms_yolov8n/tests/test_detector.py::test_letterbox_preprocess_fp16_320 PASSED [ 33%]
turbodrone/experimental/ovms_yolov8n/tests/test_detector.py::test_decode_yolov8_raw_fp16_person_filter_and_nms PASSED [ 66%]
turbodrone/experimental/ovms_yolov8n/tests/test_detector.py::test_kserve_binary_request_and_response_roundtrip PASSED [100%]

============================== 3 passed in 0.41s ===============================
```
