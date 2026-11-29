"""On-device monocular metric depth estimation and person-distance fusion via OVMS.

Uses Ultralytics YOLO26n-depth (outputs dense per-pixel metric depth in meters)
optionally fused with YOLO26n person detection for drone follow-me distance control
and 3-zone forward obstacle clearance analysis.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Sequence

import cv2
import numpy as np
import requests

COCO_PERSON_CLASS_ID = 0


@dataclass(frozen=True)
class DepthTimings:
    preprocess_ms: float
    inference_ms: float
    postprocess_ms: float

    @property
    def total_ms(self) -> float:
        return self.preprocess_ms + self.inference_ms + self.postprocess_ms

    def to_dict(self) -> dict:
        return {
            "preprocess_ms": round(self.preprocess_ms, 2),
            "inference_ms": round(self.inference_ms, 2),
            "postprocess_ms": round(self.postprocess_ms, 2),
            "total_ms": round(self.total_ms, 2),
        }


@dataclass(frozen=True)
class ZoneClearance:
    zone: str  # "left", "center", "right"
    p10_m: float
    median_m: float
    min_m: float
    status: str  # "CLEAR", "CAUTION", "BLOCKED"

    def to_dict(self) -> dict:
        return {
            "zone": self.zone,
            "p10_m": round(self.p10_m, 2),
            "median_m": round(self.median_m, 2),
            "min_m": round(self.min_m, 2),
            "status": self.status,
        }


@dataclass(frozen=True)
class ObstacleReport:
    zones: tuple[ZoneClearance, ZoneClearance, ZoneClearance]
    recommended_action: str  # "CLEAR_AHEAD", "STEER_LEFT", "STEER_RIGHT", "HOLD_OR_REVERSE"
    caution_m: float
    danger_m: float

    def to_dict(self) -> dict:
        return {
            "recommended_action": self.recommended_action,
            "caution_m": self.caution_m,
            "danger_m": self.danger_m,
            "zones": [z.to_dict() for z in self.zones],
        }


@dataclass(frozen=True)
class PersonWithDepth:
    x1: float
    y1: float
    x2: float
    y2: float
    confidence: float
    distance_m: float
    near_p10_m: float

    def to_dict(self) -> dict:
        return {
            "bbox": [round(self.x1, 2), round(self.y1, 2), round(self.x2, 2), round(self.y2, 2)],
            "confidence": round(self.confidence, 4),
            "distance_m": round(self.distance_m, 2),
            "near_p10_m": round(self.near_p10_m, 2),
        }


def preprocess_depth_image(image_bgr: np.ndarray, input_size: int) -> np.ndarray:
    """Direct scale-fill resize (matching Ultralytics DepthPredictor.scale_fill=True) to NCHW FP32."""
    resized = cv2.resize(image_bgr, (input_size, input_size), interpolation=cv2.INTER_LINEAR)
    rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB)
    chw = np.transpose(rgb, (2, 0, 1)).astype(np.float32) / 255.0
    return np.ascontiguousarray(chw[None, ...], dtype=np.float32)


def postprocess_depth_map(raw_output: np.ndarray, orig_shape: tuple[int, int]) -> np.ndarray:
    """Extract (H, W) float32 metric depth map in meters aligned to orig_shape=(orig_h, orig_w)."""
    arr = np.asarray(raw_output, dtype=np.float32)
    while arr.ndim > 2:
        arr = arr[0]
    orig_h, orig_w = orig_shape
    if arr.shape != (orig_h, orig_w):
        arr = cv2.resize(arr, (orig_w, orig_h), interpolation=cv2.INTER_LINEAR)
    return np.maximum(arr, 0.0)


def analyze_obstacle_zones(
    depth_map_m: np.ndarray,
    danger_m: float = 1.5,
    caution_m: float = 3.0,
    roi_y_start: float = 0.25,
    roi_y_end: float = 0.80,
) -> ObstacleReport:
    """Compute Left / Center / Right forward obstacle clearance from a metric depth map."""
    h, w = depth_map_m.shape[:2]
    y1 = max(0, int(round(h * roi_y_start)))
    y2 = min(h, max(y1 + 1, int(round(h * roi_y_end))))
    roi = depth_map_m[y1:y2, :]

    third = max(1, w // 3)
    slices = (
        ("left", roi[:, :third]),
        ("center", roi[:, third : 2 * third]),
        ("right", roi[:, 2 * third :]),
    )

    zones: list[ZoneClearance] = []
    for name, patch in slices:
        valid = patch[np.isfinite(patch) & (patch > 0.0)]
        if valid.size == 0:
            p10, med, mn = 0.0, 0.0, 0.0
        else:
            p10 = float(np.percentile(valid, 10))
            med = float(np.median(valid))
            mn = float(np.min(valid))

        if p10 < danger_m:
            status = "BLOCKED"
        elif p10 < caution_m:
            status = "CAUTION"
        else:
            status = "CLEAR"
        zones.append(ZoneClearance(name, p10, med, mn, status))

    left_z, center_z, right_z = zones
    if center_z.status == "CLEAR":
        action = "CLEAR_AHEAD"
    elif left_z.status == "BLOCKED" and right_z.status == "BLOCKED":
        action = "HOLD_OR_REVERSE"
    elif left_z.p10_m >= right_z.p10_m:
        action = "STEER_LEFT"
    else:
        action = "STEER_RIGHT"

    return ObstacleReport(
        zones=(left_z, center_z, right_z),
        recommended_action=action,
        caution_m=caution_m,
        danger_m=danger_m,
    )


def sample_box_distance_m(
    depth_map_m: np.ndarray,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
) -> tuple[float, float]:
    """Sample inner-torso ROI of a person bounding box for robust (median_m, p10_m) distance."""
    h, w = depth_map_m.shape[:2]
    bw = max(1.0, x2 - x1)
    bh = max(1.0, y2 - y1)

    # Inner torso region: horizontal 30%..70%, vertical 20%..65% (avoids background box corners)
    ix1 = max(0, min(w - 1, int(round(x1 + 0.30 * bw))))
    ix2 = max(ix1 + 1, min(w, int(round(x1 + 0.70 * bw))))
    iy1 = max(0, min(h - 1, int(round(y1 + 0.20 * bh))))
    iy2 = max(iy1 + 1, min(h, int(round(y1 + 0.65 * bh))))

    patch = depth_map_m[iy1:iy2, ix1:ix2]
    valid = patch[np.isfinite(patch) & (patch > 0.0)]
    if valid.size == 0:
        return 0.0, 0.0
    return float(np.median(valid)), float(np.percentile(valid, 10))


def colorize_depth_map(
    depth_map_m: np.ndarray,
    near_clip_m: float | None = None,
    far_clip_m: float | None = None,
) -> tuple[np.ndarray, float, float]:
    """Map metric depth (meters) to BGR INFERNO colormap where closer = brighter/warmer."""
    valid = depth_map_m[np.isfinite(depth_map_m) & (depth_map_m > 0.0)]
    if valid.size == 0:
        return np.zeros((*depth_map_m.shape[:2], 3), dtype=np.uint8), 0.0, 1.0

    d_min = float(np.percentile(valid, 2)) if near_clip_m is None else near_clip_m
    d_max = float(np.percentile(valid, 98)) if far_clip_m is None else far_clip_m
    if d_max <= d_min + 1e-4:
        d_max = d_min + 1.0

    # Invert so near objects are bright yellow/white (high intensity) and far objects are dark purple
    norm = 1.0 - np.clip((depth_map_m - d_min) / (d_max - d_min), 0.0, 1.0)
    u8 = (norm * 255.0).astype(np.uint8)
    colored = cv2.applyColorMap(u8, cv2.COLORMAP_INFERNO)
    return colored, d_min, d_max


def render_depth_panel(
    image_bgr: np.ndarray,
    depth_map_m: np.ndarray,
    obstacle: ObstacleReport | None = None,
    persons: Sequence[PersonWithDepth] = (),
) -> np.ndarray:
    """Create a side-by-side RGB + Metric Depth visualization with obstacle HUD and person distances."""
    left = image_bgr.copy()
    h, w = left.shape[:2]

    # Draw person boxes with metric distance
    for p in persons:
        p1 = (int(round(p.x1)), int(round(p.y1)))
        p2 = (int(round(p.x2)), int(round(p.y2)))
        color = (0, 220, 0) if p.distance_m >= 2.5 else (0, 180, 255)
        cv2.rectangle(left, p1, p2, color, 2)
        text = f"person {p.distance_m:.1f}m"
        (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 0.58, 2)
        ly = max(p1[1] - 6, th + 6)
        cv2.rectangle(left, (p1[0], ly - th - 4), (p1[0] + tw + 6, ly + 2), color, cv2.FILLED)
        cv2.putText(
            left, text, (p1[0] + 3, ly - 2), cv2.FONT_HERSHEY_SIMPLEX, 0.58, (0, 0, 0), 2, cv2.LINE_AA
        )

    # Draw 3-zone obstacle clearance HUD bar along the bottom of RGB panel
    if obstacle is not None:
        third = w // 3
        bar_h = 38
        status_colors = {
            "CLEAR": (40, 175, 40),
            "CAUTION": (0, 165, 240),
            "BLOCKED": (30, 40, 225),
        }
        for idx, z in enumerate(obstacle.zones):
            zx1 = idx * third
            zx2 = (idx + 1) * third if idx < 2 else w
            col = status_colors.get(z.status, (128, 128, 128))
            cv2.rectangle(left, (zx1, h - bar_h), (zx2, h), col, cv2.FILLED)
            cv2.rectangle(left, (zx1, h - bar_h), (zx2, h), (255, 255, 255), 1)
            ztxt = f"{z.zone.upper()}: {z.p10_m:.1f}m ({z.status})"
            cv2.putText(
                left,
                ztxt,
                (zx1 + 8, h - 12),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.50,
                (255, 255, 255),
                1,
                cv2.LINE_AA,
            )

        cv2.rectangle(left, (8, 8), (330, 38), (20, 20, 20), cv2.FILLED)
        cv2.putText(
            left,
            f"NAV: {obstacle.recommended_action}",
            (16, 29),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.60,
            (255, 255, 255),
            2,
            cv2.LINE_AA,
        )

    right, d_min, d_max = colorize_depth_map(depth_map_m)
    # Add calibrated depth colorbar legend on top-right of depth panel
    cv2.rectangle(right, (8, 8), (310, 40), (20, 20, 20), cv2.FILLED)
    cv2.putText(
        right,
        f"Depth (m): {d_min:.1f}m (near) -> {d_max:.1f}m (far)",
        (14, 29),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.48,
        (255, 255, 255),
        1,
        cv2.LINE_AA,
    )

    return np.hstack([left, right])


class OvmsDepthClient:
    """KServe v2 binary REST client for YOLO26n-depth + optional YOLO26n person fusion."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        rest_port: int = 8000,
        depth_model: str = "yolo26n_depth",
        det_model: str = "yolo26n",
        timeout: float = 15.0,
    ) -> None:
        self.base_url = f"http://{host}:{rest_port}"
        self.depth_model = depth_model
        self.det_model = det_model
        self.timeout = timeout
        self._session = requests.Session()
        self._meta: dict[str, dict] = {}

    def is_ready(self) -> bool:
        try:
            return self._session.get(f"{self.base_url}/v2/health/ready", timeout=self.timeout).status_code == 200
        except requests.RequestException:
            return False

    def get_metadata(self, model_name: str) -> dict:
        if model_name not in self._meta:
            resp = self._session.get(f"{self.base_url}/v2/models/{model_name}", timeout=self.timeout)
            resp.raise_for_status()
            self._meta[model_name] = resp.json()
        return self._meta[model_name]

    def _infer_binary(self, model_name: str, tensor: np.ndarray) -> np.ndarray:
        meta = self.get_metadata(model_name)
        in_name = meta["inputs"][0]["name"]
        out_name = meta["outputs"][0]["name"]
        arr = np.ascontiguousarray(tensor, dtype=np.float32)
        raw_bytes = arr.tobytes()

        header = {
            "inputs": [
                {
                    "name": in_name,
                    "shape": list(arr.shape),
                    "datatype": "FP32",
                    "parameters": {"binary_data_size": len(raw_bytes)},
                }
            ],
            "outputs": [{"name": out_name, "parameters": {"binary_data": True}}],
        }
        hb = json.dumps(header).encode("utf-8")
        resp = self._session.post(
            f"{self.base_url}/v2/models/{model_name}/infer",
            data=hb + raw_bytes,
            headers={
                "Content-Type": "application/octet-stream",
                "Inference-Header-Content-Length": str(len(hb)),
            },
            timeout=self.timeout,
        )
        resp.raise_for_status()
        hl = int(resp.headers["Inference-Header-Content-Length"])
        resp_meta = json.loads(resp.content[:hl].decode("utf-8"))
        out = resp_meta["outputs"][0]
        if "data" in out:
            return np.asarray(out["data"], dtype=np.float32).reshape(out["shape"])
        return np.frombuffer(resp.content[hl:], dtype=np.float32).reshape(out["shape"]).copy()

    def estimate_depth(self, image_bgr: np.ndarray) -> tuple[np.ndarray, DepthTimings]:
        meta = self.get_metadata(self.depth_model)
        input_size = int(meta["inputs"][0]["shape"][2])

        t0 = time.perf_counter()
        tensor = preprocess_depth_image(image_bgr, input_size=input_size)
        t1 = time.perf_counter()
        raw = self._infer_binary(self.depth_model, tensor)
        t2 = time.perf_counter()
        depth_map = postprocess_depth_map(raw, orig_shape=image_bgr.shape[:2])
        t3 = time.perf_counter()

        return depth_map, DepthTimings(
            preprocess_ms=(t1 - t0) * 1000.0,
            inference_ms=(t2 - t1) * 1000.0,
            postprocess_ms=(t3 - t2) * 1000.0,
        )

    def detect_persons_with_depth(
        self,
        image_bgr: np.ndarray,
        depth_map_m: np.ndarray,
        conf_threshold: float = 0.30,
    ) -> tuple[list[PersonWithDepth], float]:
        """Run YOLO26n person detection via OVMS and sample metric depth per person."""
        t0 = time.perf_counter()
        meta = self.get_metadata(self.det_model)
        input_size = int(meta["inputs"][0]["shape"][2])

        orig_h, orig_w = image_bgr.shape[:2]
        scale = min(input_size / orig_h, input_size / orig_w)
        new_w, new_h = int(round(orig_w * scale)), int(round(orig_h * scale))
        pad_w, pad_h = (input_size - new_w) / 2.0, (input_size - new_h) / 2.0
        resized = cv2.resize(image_bgr, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
        top, bottom = int(round(pad_h - 0.1)), int(round(pad_h + 0.1))
        left, right = int(round(pad_w - 0.1)), int(round(pad_w + 0.1))
        padded = cv2.copyMakeBorder(
            resized, top, bottom, left, right, cv2.BORDER_CONSTANT, value=(114, 114, 114)
        )
        rgb = cv2.cvtColor(padded, cv2.COLOR_BGR2RGB)
        tensor = np.ascontiguousarray(
            (np.transpose(rgb, (2, 0, 1)).astype(np.float32) / 255.0)[None, ...],
            dtype=np.float32,
        )

        raw = self._infer_binary(self.det_model, tensor)
        det_ms = (time.perf_counter() - t0) * 1000.0
        if raw.ndim == 3 and raw.shape[0] == 1:
            raw = raw[0]

        persons: list[PersonWithDepth] = []
        for row in raw:
            score = float(row[4])
            cls_id = int(round(float(row[5])))
            if score < conf_threshold or cls_id != COCO_PERSON_CLASS_ID:
                continue
            x1 = max(0.0, min((float(row[0]) - left) / scale, float(orig_w)))
            y1 = max(0.0, min((float(row[1]) - top) / scale, float(orig_h)))
            x2 = max(0.0, min((float(row[2]) - left) / scale, float(orig_w)))
            y2 = max(0.0, min((float(row[3]) - top) / scale, float(orig_h)))
            if x2 <= x1 or y2 <= y1:
                continue
            med_m, p10_m = sample_box_distance_m(depth_map_m, x1, y1, x2, y2)
            persons.append(PersonWithDepth(x1, y1, x2, y2, score, med_m, p10_m))

        persons.sort(key=lambda p: p.distance_m)
        return persons, det_ms
