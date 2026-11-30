"""Unit tests for YOLO26n preprocessing, postprocessing, and person filtering."""

from __future__ import annotations

import numpy as np

from detector import (
    COCO_PERSON_CLASS_ID,
    decode_yolo26_output,
    letterbox_preprocess,
)


def test_letterbox_preprocess_preserves_aspect_and_shape() -> None:
    # 720p landscape image (720x1280)
    img = np.zeros((720, 1280, 3), dtype=np.uint8)
    img[:, :, 2] = 255  # Pure red in BGR

    tensor, transform = letterbox_preprocess(img, input_size=640)

    assert tensor.shape == (1, 3, 640, 640)
    assert tensor.dtype == np.float32
    assert transform.scale == 640 / 1280  # 0.5
    assert transform.pad_x == 0.0
    assert transform.pad_y == 140.0  # (640 - 360) / 2
    # Inside image region (y=320, x=320): BGR red -> RGB channel 0 == 1.0, channels 1,2 == 0.0
    assert np.isclose(tensor[0, 0, 320, 320], 1.0)
    assert np.isclose(tensor[0, 1, 320, 320], 0.0)
    assert np.isclose(tensor[0, 2, 320, 320], 0.0)
    # Top padding region (y=10, x=320): 114 / 255
    assert np.isclose(tensor[0, 0, 10, 320], 114.0 / 255.0, atol=1e-4)


def test_decode_yolo26_end2end_filters_person_and_unscales() -> None:
    img = np.zeros((720, 1280, 3), dtype=np.uint8)
    _, transform = letterbox_preprocess(img, input_size=640)

    # End-to-end YOLO26 format: (1, 300, 6) -> [x1, y1, x2, y2, conf, class_id]
    raw = np.zeros((1, 300, 6), dtype=np.float32)
    # Person (class 0) at letterbox [100, 190, 200, 390] -> orig [200, 100, 400, 500]
    raw[0, 0] = [100.0, 190.0, 200.0, 390.0, 0.91, 0.0]
    # Car (class 2) with high confidence -> should be filtered out for person-only
    raw[0, 1] = [50.0, 200.0, 150.0, 300.0, 0.95, 2.0]
    # Low-confidence person -> should be filtered out by conf_threshold
    raw[0, 2] = [300.0, 200.0, 400.0, 350.0, 0.10, 0.0]

    persons = decode_yolo26_output(
        raw,
        transform=transform,
        conf_threshold=0.25,
        target_classes=(COCO_PERSON_CLASS_ID,),
    )
    assert len(persons) == 1
    det = persons[0]
    assert det.class_id == 0
    assert det.label == "person"
    assert np.isclose(det.confidence, 0.91, atol=1e-4)
    assert np.isclose(det.x1, 200.0, atol=1e-3)
    assert np.isclose(det.y1, 100.0, atol=1e-3)
    assert np.isclose(det.x2, 400.0, atol=1e-3)
    assert np.isclose(det.y2, 500.0, atol=1e-3)

    all_objs = decode_yolo26_output(
        raw,
        transform=transform,
        conf_threshold=0.25,
        target_classes=None,
    )
    assert [d.label for d in all_objs] == ["car", "person"]


def test_decode_yolo26_raw_fallback_with_nms() -> None:
    img = np.zeros((640, 640, 3), dtype=np.uint8)
    _, transform = letterbox_preprocess(img, input_size=640)

    # Raw format: (1, 84, 3) -> 4 box coords (cx, cy, w, h) + 80 class scores
    raw = np.zeros((1, 84, 3), dtype=np.float32)
    # Two overlapping person detections -> NMS keeps higher confidence
    raw[0, :4, 0] = [100.0, 100.0, 80.0, 160.0]
    raw[0, 4 + 0, 0] = 0.85
    raw[0, :4, 1] = [102.0, 102.0, 80.0, 160.0]
    raw[0, 4 + 0, 1] = 0.70
    # Separate dog detection (class 16) -> filtered out
    raw[0, :4, 2] = [400.0, 400.0, 60.0, 60.0]
    raw[0, 4 + 16, 2] = 0.90

    persons = decode_yolo26_output(
        raw,
        transform=transform,
        conf_threshold=0.25,
        iou_threshold=0.45,
        target_classes=(COCO_PERSON_CLASS_ID,),
    )
    assert len(persons) == 1
    assert np.isclose(persons[0].confidence, 0.85, atol=1e-4)
    assert np.isclose(persons[0].x1, 60.0, atol=1e-3)
    assert np.isclose(persons[0].y1, 20.0, atol=1e-3)
    assert np.isclose(persons[0].x2, 140.0, atol=1e-3)
    assert np.isclose(persons[0].y2, 180.0, atol=1e-3)
