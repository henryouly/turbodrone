"""Unit tests for YOLOv8n FP16 preprocessing, postprocessing, and binary KServe framing."""

from __future__ import annotations

import json
import numpy as np

from detector import (
    COCO_PERSON_CLASS_ID,
    build_kserve_binary_request,
    decode_yolov8_output,
    letterbox_preprocess,
    parse_kserve_response,
)


def test_letterbox_preprocess_fp16_320() -> None:
    img = np.zeros((720, 1280, 3), dtype=np.uint8)
    img[:, :, 2] = 255  # Pure red in BGR

    tensor, transform = letterbox_preprocess(img, input_size=320, dtype=np.float16)

    assert tensor.shape == (1, 3, 320, 320)
    assert tensor.dtype == np.float16
    assert tensor.nbytes == 1 * 3 * 320 * 320 * 2
    assert transform.scale == 320 / 1280  # 0.25
    assert transform.pad_x == 0.0
    assert transform.pad_y == 70.0  # (320 - 180) / 2
    assert np.isclose(float(tensor[0, 0, 160, 160]), 1.0, atol=1e-3)
    assert np.isclose(float(tensor[0, 1, 160, 160]), 0.0, atol=1e-3)
    assert np.isclose(float(tensor[0, 0, 5, 160]), 114.0 / 255.0, atol=2e-3)


def test_decode_yolov8_raw_fp16_person_filter_and_nms() -> None:
    img = np.zeros((320, 320, 3), dtype=np.uint8)
    _, transform = letterbox_preprocess(img, input_size=320, dtype=np.float16)

    # YOLOv8n 320x320 raw FP16 output shape: (1, 84, 2100)
    raw = np.zeros((1, 84, 2100), dtype=np.float16)
    # Two overlapping person detections -> NMS keeps higher confidence
    raw[0, :4, 0] = [100.0, 120.0, 60.0, 140.0]
    raw[0, 4 + 0, 0] = 0.88
    raw[0, :4, 1] = [102.0, 121.0, 60.0, 140.0]
    raw[0, 4 + 0, 1] = 0.71
    # Bus (class 5) with high confidence -> filtered out in person-only mode
    raw[0, :4, 2] = [200.0, 160.0, 100.0, 80.0]
    raw[0, 4 + 5, 2] = 0.93
    # Low confidence person -> filtered out by threshold
    raw[0, :4, 3] = [50.0, 50.0, 20.0, 40.0]
    raw[0, 4 + 0, 3] = 0.12

    persons = decode_yolov8_output(
        raw,
        transform=transform,
        conf_threshold=0.25,
        iou_threshold=0.45,
        target_classes=(COCO_PERSON_CLASS_ID,),
    )
    assert len(persons) == 1
    assert persons[0].label == "person"
    assert persons[0].class_id == 0
    assert np.isclose(persons[0].confidence, 0.88, atol=1e-2)
    assert np.isclose(persons[0].x1, 70.0, atol=1e-1)
    assert np.isclose(persons[0].y1, 50.0, atol=1e-1)
    assert np.isclose(persons[0].x2, 130.0, atol=1e-1)
    assert np.isclose(persons[0].y2, 190.0, atol=1e-1)

    all_objs = decode_yolov8_output(
        raw,
        transform=transform,
        conf_threshold=0.25,
        iou_threshold=0.45,
        target_classes=None,
    )
    assert [d.label for d in all_objs] == ["bus", "person"]


def test_kserve_binary_request_and_response_roundtrip() -> None:
    tensor = np.ones((1, 3, 4, 4), dtype=np.float16) * 0.5
    body, header_len = build_kserve_binary_request("images", "output0", tensor, binary_output=True)
    header = json.loads(body[:header_len].decode("utf-8"))
    assert header["inputs"][0]["datatype"] == "FP16"
    assert header["inputs"][0]["parameters"]["binary_data_size"] == tensor.nbytes
    assert header["outputs"][0]["parameters"]["binary_data"] is True
    assert len(body) - header_len == tensor.nbytes

    # Simulated binary response
    out = np.arange(12, dtype=np.float16).reshape(1, 3, 4)
    resp_header = json.dumps(
        {"outputs": [{"name": "output0", "datatype": "FP16", "shape": [1, 3, 4]}]}
    ).encode("utf-8")
    parsed_bin = parse_kserve_response(resp_header + out.tobytes(), str(len(resp_header)))
    assert parsed_bin.dtype == np.float16
    assert parsed_bin.shape == (1, 3, 4)
    assert np.array_equal(parsed_bin, out)

    # Simulated JSON response
    resp_json = json.dumps(
        {"outputs": [{"name": "output0", "datatype": "FP16", "shape": [1, 3, 4], "data": out.ravel().tolist()}]}
    ).encode("utf-8")
    parsed_json = parse_kserve_response(resp_json, None)
    assert parsed_json.dtype == np.float16
    assert parsed_json.shape == (1, 3, 4)
    assert np.allclose(parsed_json, out)


def test_nhwc_u8_letterbox_and_person_only_5ch_decode() -> None:
    img = np.zeros((720, 1280, 3), dtype=np.uint8)
    img[:, :, 2] = 255  # Pure red in BGR

    tensor, transform = letterbox_preprocess(
        img, input_size=320, dtype=np.uint8, layout="NHWC", direct_resize=False
    )
    assert tensor.shape == (1, 320, 320, 3)
    assert tensor.dtype == np.uint8
    assert tensor[0, 160, 160, 2] == 255
    assert tensor[0, 5, 160, 0] == 114

    # Person-only sliced output: (1, 5, 2100) -> [cx, cy, w, h, person_conf]
    raw = np.zeros((1, 5, 2100), dtype=np.float32)
    raw[0, :4, 0] = [160.0, 160.0, 80.0, 100.0]
    raw[0, 4, 0] = 0.83
    raw[0, :4, 1] = [161.0, 161.0, 80.0, 100.0]
    raw[0, 4, 1] = 0.60  # suppressed by NMS

    dets = decode_yolov8_output(raw, transform=transform, conf_threshold=0.25)
    assert len(dets) == 1
    assert dets[0].label == "person"
    assert np.isclose(dets[0].confidence, 0.83, atol=1e-4)

