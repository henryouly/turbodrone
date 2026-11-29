"""Unit tests for SCRFD decoding, 5-point ArcFace alignment, and face quality gating."""

from __future__ import annotations

import cv2
import numpy as np

from face_models import (
    ARCFACE_REF_LANDMARKS,
    FaceDetection,
    align_face_112,
    decode_scrfd_outputs,
    evaluate_face_quality,
    preprocess_scrfd,
)


def test_preprocess_scrfd_aspect_and_normalization() -> None:
    img = np.full((360, 640, 3), 255, dtype=np.uint8)
    tensor, scale = preprocess_scrfd(img, input_size=640)

    assert tensor.shape == (1, 3, 640, 640)
    assert tensor.dtype == np.float32
    assert np.isclose(scale, 1.0)
    # Inside image region: (255 - 127.5) / 128.0
    assert np.isclose(tensor[0, 0, 100, 100], (255.0 - 127.5) / 128.0, atol=1e-4)
    # Bottom padded region (zero pixels): (0 - 127.5) / 128.0
    assert np.isclose(tensor[0, 0, 500, 100], -127.5 / 128.0, atol=1e-4)


def test_decode_scrfd_outputs_recovers_box_and_landmarks() -> None:
    # Construct synthetic 9-tensor SCRFD output for 640x640 input (strides 8, 16, 32; 2 anchors/cell)
    s8_n, s16_n, s32_n = 80 * 80 * 2, 40 * 40 * 2, 20 * 20 * 2
    outputs = {
        "443": np.zeros((s8_n, 1), dtype=np.float32),
        "468": np.zeros((s16_n, 1), dtype=np.float32),
        "493": np.zeros((s32_n, 1), dtype=np.float32),
        "446": np.zeros((s8_n, 4), dtype=np.float32),
        "471": np.zeros((s16_n, 4), dtype=np.float32),
        "496": np.zeros((s32_n, 4), dtype=np.float32),
        "449": np.zeros((s8_n, 10), dtype=np.float32),
        "474": np.zeros((s16_n, 10), dtype=np.float32),
        "499": np.zeros((s32_n, 10), dtype=np.float32),
    }

    # Activate stride-32 cell at row=5, col=6 -> center = (6*32, 5*32) = (192, 160)
    cell_idx = (5 * 20 + 6) * 2
    outputs["493"][cell_idx, 0] = 0.92
    # Box distances in stride units: l=1, t=1, r=1, b=1 -> [160, 128, 224, 192]
    outputs["496"][cell_idx] = [1.0, 1.0, 1.0, 1.0]
    # 5 landmarks at offsets from center (192, 160)
    outputs["499"][cell_idx] = [-0.5, -0.25, 0.5, -0.25, 0.0, 0.0, -0.25, 0.5, 0.25, 0.5]

    dets = decode_scrfd_outputs(
        outputs,
        det_scale=0.5,  # original image was 1280x1280
        orig_shape=(1280, 1280),
        input_size=640,
        score_threshold=0.5,
    )
    assert len(dets) == 1
    d = dets[0]
    assert np.isclose(d.score, 0.92, atol=1e-4)
    assert np.allclose([d.x1, d.y1, d.x2, d.y2], [320.0, 256.0, 448.0, 384.0], atol=1e-2)
    # Nose tip (index 2) is at center (192, 160) / 0.5 = (384, 320)
    assert np.allclose(d.landmarks[2], [384.0, 320.0], atol=1e-2)


def test_align_face_112_recovers_canonical_landmarks() -> None:
    # Draw distinct markers at transformed reference landmarks (scaled by 2x and shifted)
    img = np.zeros((400, 400, 3), dtype=np.uint8)
    src_kps = ARCFACE_REF_LANDMARKS * 2.0 + np.array([50.0, 60.0], dtype=np.float32)
    for x, y in src_kps:
        cv2.circle(img, (int(round(x)), int(round(y))), 4, (255, 255, 255), -1)

    aligned = align_face_112(img, src_kps)
    assert aligned.shape == (112, 112, 3)
    # Verify each canonical ArcFace landmark pixel is bright after alignment
    for rx, ry in ARCFACE_REF_LANDMARKS:
        val = int(aligned[int(round(ry)), int(round(rx)), 0])
        assert val > 150


def test_face_quality_gate_rejects_small_and_blurry() -> None:
    kps = ARCFACE_REF_LANDMARKS.copy()
    sharp_img = np.zeros((112, 112, 3), dtype=np.uint8)
    cv2.rectangle(sharp_img, (20, 20), (90, 90), (255, 255, 255), 3)

    small_face = FaceDetection(10, 10, 30, 30, 0.95, kps)
    q_small = evaluate_face_quality(small_face, sharp_img, min_face_size=32.0)
    assert not q_small.passed
    assert "face_too_small" in q_small.reason

    big_face = FaceDetection(10, 10, 110, 110, 0.95, kps)
    blurry_img = np.full((112, 112, 3), 128, dtype=np.uint8)
    q_blur = evaluate_face_quality(big_face, blurry_img, min_sharpness=20.0)
    assert not q_blur.passed
    assert "blurry" in q_blur.reason

    q_ok = evaluate_face_quality(big_face, sharp_img, min_face_size=32.0, min_sharpness=20.0)
    assert q_ok.passed
