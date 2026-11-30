# Proof of Work — On-Device YOLO26n Person Detection on OVMS (`2023.0-gpu`)

## 1. Visual Verification (Live OVMS Inference Output)

Both images below were produced end-to-end by running [`client.py`](client.py) against the live `openvino/model_server:2023.0-gpu` Docker container serving `models/yolo26n/1/yolo26n.onnx` (ONNX opset 12, end-to-end `(1, 300, 6)`), filtered to COCO `person` (class `0`).

| `bus.jpg` — 4 persons detected (`0.85`, `0.85`, `0.84`, `0.56`); bus filtered out | `zidane.jpg` — 2 persons detected (`0.90`, `0.79`); ties filtered out |
|---|---|
| ![bus.jpg detections](docs/bus_detected.jpg) | ![zidane.jpg detections](docs/zidane_detected.jpg) |

---

## 2. Container Verification (`openvino/model_server:2023.0-gpu`)

### Image & Runtime Version
```text
$ docker run --rm openvino/model_server:2023.0-gpu --version
OpenVINO Model Server 2023.0.c0bee9c6
OpenVINO backend 2023.0.0.10926.b4452d56304
```

### Finding: Native OpenVINO 2026 IR Rejected by OVMS 2023.0
Exporting `yolo26n.pt` directly to OpenVINO IR with `openvino==2026.4.1` produced `opset14` `MaxPool` nodes rejected by OVMS 2023.0:
```text
[serving][error][modelinstance.cpp:605] Error: Check 'false' failed at src/inference/src/core.cpp:100:
Converting input model
Cannot create MaxPool layer __module.model.9.m/aten::max_pool2d/MaxPool id:185 from unsupported opset: opset14
```

### Fix Verified: ONNX Opset 12 End-to-End `(1, 300, 6)` Loads Cleanly in OVMS 2023.0-gpu
```text
$ .venv/bin/python export_model.py
YOLO26n summary (fused): 120 layers, 2,408,932 parameters, 0 gradients, 5.5 GFLOPs
ONNX: export success ✅ 1.1s, saved as 'yolo26n.onnx' (9.5 MB)
Input      : name='images' shape=[1,3,640,640] dtype=<Type: 'float32'>
Output     : name='output0' shape=[1,300,6] dtype=<Type: 'float32'>
```

OVMS `2023.0-gpu` container logs confirming `AVAILABLE`:
```text
[serving][info][grpcservermodule.cpp:169] Started gRPC server on port 9000
[serving][info][httpservermodule.cpp:48] Started REST server at 0.0.0.0:8000
[modelmanager][info][modelinstance.cpp:443] Input name: images; mapping_name: images; shape: (1,3,640,640); precision: FP32; layout: N...
[modelmanager][info][modelinstance.cpp:491] Output name: output0; mapping_name: output0; shape: (1,300,6); precision: FP32; layout: N...
[modelmanager][info][modelinstance.cpp:709] OVMS set plugin settings key: PERFORMANCE_HINT; value: LATENCY;
[serving][info][modelinstance.cpp:793] Loaded model yolo26n; version: 1; batch size: 1; No of InferRequests: 2
[serving][info][modelversionstatus.cpp:109] STATUS CHANGE: Version 1 of model yolo26n status change. New status: ( "state": "AVAILABLE", "error_code": "OK" )
```

---

## 3. Live KServe v2 Health, Metadata & Detection Output

### `python client.py --health`
```json
{
  "ready": true,
  "metadata": {
    "name": "yolo26n",
    "versions": ["1"],
    "platform": "OpenVINO",
    "inputs": [
      { "name": "images", "datatype": "FP32", "shape": [1, 3, 640, 640] }
    ],
    "outputs": [
      { "name": "output0", "datatype": "FP32", "shape": [1, 300, 6] }
    ]
  }
}
```

### `python client.py --image bus.jpg` (End-to-End `(1, 300, 6)`)
```json
{
  "image": ".venv/lib/python3.12/site-packages/ultralytics/assets/bus.jpg",
  "protocol": "kserve-rest-binary",
  "timings_ms": {
    "preprocess": 28.26,
    "inference": 204.22,
    "postprocess": 0.2,
    "total": 232.67
  },
  "detections": [
    { "x1": 47.04,  "y1": 397.75, "x2": 237.68, "y2": 901.59, "confidence": 0.8548, "class_id": 0, "label": "person" },
    { "x1": 223.57, "y1": 407.0,  "x2": 345.86, "y2": 861.3,  "confidence": 0.845,  "class_id": 0, "label": "person" },
    { "x1": 669.09, "y1": 387.31, "x2": 810.0,  "y2": 880.1,  "confidence": 0.8373, "class_id": 0, "label": "person" },
    { "x1": 0.0,    "y1": 552.99, "x2": 59.66,  "y2": 872.6,  "confidence": 0.5567, "class_id": 0, "label": "person" }
  ]
}
```

---

## 4. Measured Benchmarks (CPU Fallback in VM, Intel Xeon 2.30 GHz)

| Protocol | Port | Mean Preprocess | Mean OVMS Infer | Mean Postprocess | End-to-End (p50 / p95) | Notes |
|---|---|---|---|---|---|---|
| `kserve-rest-binary` (20 runs) | 8000 | 7.25 ms | **168.22 ms** | 2.35 ms (raw) / **0.20 ms** (end-to-end) | **174.78 ms / 203.20 ms** (5.6 FPS) | Raw FP32 binary payload; **16× faster** than JSON REST |
| `tfs-rest` (JSON) | 8000 | 24.54 ms | 2,724.58 ms | 14.31 ms | 2,763.43 ms (0.4 FPS) | Bottlenecked by JSON serialization of 1.23M floats |

> **Note:** This VM has no `/dev/dri` Intel GPU, so benchmarks were measured via `docker-compose.cpu.yml`. On an on-device Intel iGPU/Arc using `docker-compose.yml` (`target_device: GPU`), inference latency drops significantly.

---

## 5. Unit Tests (`pytest -v`)

```text
tests/test_detector.py::test_letterbox_preprocess_preserves_aspect_and_shape PASSED [ 33%]
tests/test_detector.py::test_decode_yolo26_end2end_filters_person_and_unscales PASSED [ 66%]
tests/test_detector.py::test_decode_yolo26_raw_fallback_with_nms PASSED  [100%]

============================== 3 passed in 0.33s ===============================
```
