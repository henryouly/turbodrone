"""Unit tests for metric depth preprocessing, 3-zone obstacle clearance, and person distance sampling."""

from __future__ import annotations

import numpy as np

from depth_estimator import (
    PersonWithDepth,
    analyze_obstacle_zones,
    colorize_depth_map,
    postprocess_depth_map,
    preprocess_depth_image,
    render_depth_panel,
    sample_box_distance_m,
)


def test_preprocess_and_postprocess_shapes() -> None:
    img = np.zeros((720, 1280, 3), dtype=np.uint8)
    img[:, :, 2] = 255  # BGR red -> RGB channel 0 = 1.0
    tensor = preprocess_depth_image(img, input_size=512)
    assert tensor.shape == (1, 3, 512, 512)
    assert tensor.dtype == np.float32
    assert np.isclose(tensor[0, 0, 100, 100], 1.0)
    assert np.isclose(tensor[0, 2, 100, 100], 0.0)

    raw_depth = np.full((1, 1, 512, 512), 4.25, dtype=np.float32)
    restored = postprocess_depth_map(raw_depth, orig_shape=(720, 1280))
    assert restored.shape == (720, 1280)
    assert np.allclose(restored, 4.25, atol=1e-4)


def test_obstacle_zones_steer_toward_clearer_side() -> None:
    # Center blocked (0.8m), left clear (5.0m), right caution (2.0m) -> STEER_LEFT
    depth = np.full((300, 300), 5.0, dtype=np.float32)
    depth[:, 100:200] = 0.8
    depth[:, 200:300] = 2.0

    rep = analyze_obstacle_zones(depth, danger_m=1.5, caution_m=3.0)
    assert rep.zones[0].status == "CLEAR"
    assert rep.zones[1].status == "BLOCKED"
    assert rep.zones[2].status == "CAUTION"
    assert rep.recommended_action == "STEER_LEFT"

    # All three zones blocked -> HOLD_OR_REVERSE
    blocked = np.full((300, 300), 0.7, dtype=np.float32)
    rep_stop = analyze_obstacle_zones(blocked, danger_m=1.5, caution_m=3.0)
    assert rep_stop.recommended_action == "HOLD_OR_REVERSE"


def test_sample_box_distance_ignores_far_background_corners() -> None:
    # Person box [100, 100, 200, 300]: background=12m, inner torso=2.5m
    depth = np.full((400, 400), 12.0, dtype=np.float32)
    depth[130:250, 125:175] = 2.5

    med_m, p10_m = sample_box_distance_m(depth, 100, 100, 200, 300)
    assert np.isclose(med_m, 2.5, atol=1e-3)
    assert np.isclose(p10_m, 2.5, atol=1e-3)


def test_render_depth_panel_outputs_side_by_side_bgr() -> None:
    img = np.zeros((240, 320, 3), dtype=np.uint8)
    depth = np.linspace(1.0, 10.0, 240 * 320, dtype=np.float32).reshape(240, 320)
    colored, d_min, d_max = colorize_depth_map(depth)
    assert colored.shape == (240, 320, 3)
    assert d_max > d_min

    obs = analyze_obstacle_zones(depth)
    panel = render_depth_panel(
        img,
        depth,
        obstacle=obs,
        persons=[PersonWithDepth(40, 40, 120, 200, 0.9, 3.2, 2.9)],
    )
    assert panel.shape == (240, 640, 3)
