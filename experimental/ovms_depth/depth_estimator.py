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


def preprocess_depth_image(
    image_bgr: np.ndarray,
    input_size: int,
    layout: str = "NCHW",
    dtype: np.dtype | type = np.float32,
) -> np.ndarray:
    """Direct scale-fill resize (matching Ultralytics DepthPredictor.scale_fill=True)."""
    resized = cv2.resize(image_bgr, (input_size, input_size), interpolation=cv2.INTER_LINEAR)
    np_dtype = np.dtype(dtype)
    if layout == "NHWC":
        if np_dtype == np.uint8:
            return np.ascontiguousarray(resized[None, ...], dtype=np.uint8)
        return np.ascontiguousarray(resized[None, ...].astype(np.float32) / 255.0, dtype=np_dtype)
    rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB)
    if np_dtype == np.uint8:
        return np.ascontiguousarray(np.transpose(rgb, (2, 0, 1))[None, ...], dtype=np.uint8)
    chw = np.transpose(rgb, (2, 0, 1)).astype(np.float32) / 255.0
    return np.ascontiguousarray(chw[None, ...], dtype=np_dtype)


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


def _nms_xyxy(boxes: np.ndarray, scores: np.ndarray, iou_threshold: float = 0.45) -> list[int]:
    if len(boxes) == 0:
        return []
    x1, y1, x2, y2 = boxes[:, 0], boxes[:, 1], boxes[:, 2], boxes[:, 3]
    areas = np.maximum(0.0, x2 - x1) * np.maximum(0.0, y2 - y1)
    order = scores.argsort()[::-1]
    keep: list[int] = []
    while order.size > 0:
        i = int(order[0])
        keep.append(i)
        if order.size == 1:
            break
        xx1 = np.maximum(x1[i], x1[order[1:]])
        yy1 = np.maximum(y1[i], y1[order[1:]])
        xx2 = np.minimum(x2[i], x2[order[1:]])
        yy2 = np.minimum(y2[i], y2[order[1:]])
        inter = np.maximum(0.0, xx2 - xx1) * np.maximum(0.0, yy2 - yy1)
        iou = inter / (areas[i] + areas[order[1:]] - inter + 1e-6)
        order = order[1:][iou <= iou_threshold]
    return keep


class OvmsDepthClient:
    """KServe v2 REST (binary & JPEG) / gRPC client for YOLO26n-depth + YOLO26n person fusion."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        rest_port: int = 8000,
        grpc_port: int = 9000,
        depth_model: str = "yolo26n_depth_320",
        det_model: str = "yolo26n",
        protocol: str = "kserve-rest-jpeg",
        timeout: float = 30.0,
    ) -> None:
        self.host = host
        self.rest_port = rest_port
        self.grpc_port = grpc_port
        self.base_url = f"http://{host}:{rest_port}"
        self.depth_model = depth_model
        self.det_model = det_model
        self.protocol = protocol
        self.timeout = timeout
        self._session = requests.Session()
        self._meta: dict[str, dict] = {}
        self._grpc_client = None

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

    @staticmethod
    def _input_spec(meta: dict) -> tuple[int, str, np.dtype, str]:
        inp = meta["inputs"][0]
        shape = [int(d) for d in inp["shape"]]
        dtype_str = inp.get("datatype", "FP32")
        dtype_map = {"UINT8": np.uint8, "FP16": np.float16, "FP32": np.float32}
        np_dtype = np.dtype(dtype_map.get(dtype_str, np.float32))
        if len(shape) == 4 and shape[3] == 3 and shape[1] != 3:
            return shape[1], "NHWC", np_dtype, dtype_str
        return shape[2], "NCHW", np_dtype, dtype_str

    def _infer_binary(self, model_name: str, tensor: np.ndarray, dtype_str: str = "FP32") -> tuple[np.ndarray, int, int]:
        meta = self.get_metadata(model_name)
        in_name = meta["inputs"][0]["name"]
        out_name = meta["outputs"][0]["name"]
        arr = np.ascontiguousarray(tensor)
        raw_bytes = arr.tobytes()

        header = {
            "inputs": [
                {
                    "name": in_name,
                    "shape": list(arr.shape),
                    "datatype": dtype_str,
                    "parameters": {"binary_data_size": len(raw_bytes)},
                }
            ],
            "outputs": [{"name": out_name, "parameters": {"binary_data": True}}],
        }
        hb = json.dumps(header, separators=(",", ":")).encode("utf-8")
        body = hb + raw_bytes
        resp = self._session.post(
            f"{self.base_url}/v2/models/{model_name}/infer",
            data=body,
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
            res = np.asarray(out["data"], dtype=np.float32).reshape(out["shape"])
        else:
            res = np.frombuffer(resp.content[hl:], dtype=np.float32).reshape(out["shape"]).copy()
        return res, len(body), len(resp.content)

    def _infer_jpeg(self, model_name: str, image_bgr_resized: np.ndarray) -> tuple[np.ndarray, int, int]:
        meta = self.get_metadata(model_name)
        in_name = meta["inputs"][0]["name"]
        out_name = meta["outputs"][0]["name"]
        ok, enc = cv2.imencode(".jpg", image_bgr_resized, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
        if not ok:
            raise RuntimeError("Failed to encode JPEG")
        jpg = enc.tobytes()
        framed = len(jpg).to_bytes(4, "little") + jpg
        header = {
            "inputs": [
                {
                    "name": in_name,
                    "shape": [1],
                    "datatype": "BYTES",
                    "parameters": {"binary_data_size": len(framed)},
                }
            ],
            "outputs": [{"name": out_name, "parameters": {"binary_data": True}}],
        }
        hb = json.dumps(header, separators=(",", ":")).encode("utf-8")
        body = hb + framed
        resp = self._session.post(
            f"{self.base_url}/v2/models/{model_name}/infer",
            data=body,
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
        res = np.frombuffer(resp.content[hl:], dtype=np.float32).reshape(out["shape"]).copy()
        return res, len(body), len(resp.content)

    def _infer_grpc(
        self, model_name: str, tensor: np.ndarray, dtype_str: str, compression: str | None = "deflate"
    ) -> tuple[np.ndarray, int, int]:
        import tritonclient.grpc as grpcclient

        meta = self.get_metadata(model_name)
        in_name = meta["inputs"][0]["name"]
        out_name = meta["outputs"][0]["name"]
        if self._grpc_client is None:
            self._grpc_client = grpcclient.InferenceServerClient(url=f"{self.host}:{self.grpc_port}")
        infer_in = grpcclient.InferInput(in_name, list(tensor.shape), dtype_str)
        infer_in.set_data_from_numpy(tensor)
        infer_out = grpcclient.InferRequestedOutput(out_name)
        res = self._grpc_client.infer(
            model_name=model_name,
            inputs=[infer_in],
            outputs=[infer_out],
            compression_algorithm=compression,
        )
        arr = res.as_numpy(out_name)
        return arr, tensor.nbytes, arr.nbytes

    def _infer(self, model_name: str, tensor: np.ndarray, layout: str, dtype_str: str) -> tuple[np.ndarray, int, int]:
        if self.protocol == "kserve-rest-jpeg" and layout == "NHWC" and dtype_str == "UINT8":
            return self._infer_jpeg(model_name, tensor[0])
        if self.protocol == "kserve-grpc-deflate":
            return self._infer_grpc(model_name, tensor, dtype_str, compression="deflate")
        if self.protocol == "kserve-grpc":
            return self._infer_grpc(model_name, tensor, dtype_str, compression=None)
        return self._infer_binary(model_name, tensor, dtype_str=dtype_str)

    def estimate_depth(self, image_bgr: np.ndarray) -> tuple[np.ndarray, DepthTimings]:
        meta = self.get_metadata(self.depth_model)
        input_size, layout, np_dtype, dtype_str = self._input_spec(meta)

        t0 = time.perf_counter()
        tensor = preprocess_depth_image(image_bgr, input_size=input_size, layout=layout, dtype=np_dtype)
        t1 = time.perf_counter()
        raw, _, _ = self._infer(self.depth_model, tensor, layout=layout, dtype_str=dtype_str)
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
        iou_threshold: float = 0.45,
    ) -> tuple[list[PersonWithDepth], float]:
        """Run YOLO26n person detection via OVMS and sample metric depth per person."""
        t0 = time.perf_counter()
        meta = self.get_metadata(self.det_model)
        input_size, layout, np_dtype, dtype_str = self._input_spec(meta)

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
        if layout == "NHWC":
            tensor = (
                np.ascontiguousarray(padded[None, ...], dtype=np.uint8)
                if np_dtype == np.uint8
                else np.ascontiguousarray(padded[None, ...].astype(np.float32) / 255.0, dtype=np_dtype)
            )
        else:
            rgb = cv2.cvtColor(padded, cv2.COLOR_BGR2RGB)
            tensor = (
                np.ascontiguousarray(np.transpose(rgb, (2, 0, 1))[None, ...], dtype=np.uint8)
                if np_dtype == np.uint8
                else np.ascontiguousarray(
                    (np.transpose(rgb, (2, 0, 1)).astype(np.float32) / 255.0)[None, ...],
                    dtype=np_dtype,
                )
            )

        raw, _, _ = self._infer(self.det_model, tensor, layout=layout, dtype_str=dtype_str)
        det_ms = (time.perf_counter() - t0) * 1000.0
        arr = np.asarray(raw, dtype=np.float32)
        if arr.ndim == 3 and arr.shape[0] == 1:
            arr = arr[0]

        persons: list[PersonWithDepth] = []
        if arr.ndim == 2 and arr.shape[1] == 6:
            # End-to-end (N, 6): [x1, y1, x2, y2, conf, cls]
            for row in arr:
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
        elif arr.ndim == 2 and arr.shape[0] >= 5:
            # Raw (5, N) person-only or (84, N) full COCO -> NMS
            preds = arr.T
            if arr.shape[0] == 5:
                scores = preds[:, 4]
                mask = scores >= conf_threshold
            else:
                cls_scores = preds[:, 4:]
                cls_ids = np.argmax(cls_scores, axis=1)
                scores = cls_scores[np.arange(len(preds)), cls_ids]
                mask = (scores >= conf_threshold) & (cls_ids == COCO_PERSON_CLASS_ID)
            if np.any(mask):
                b = preds[mask, :4]
                boxes = np.empty_like(b)
                boxes[:, 0] = b[:, 0] - b[:, 2] * 0.5
                boxes[:, 1] = b[:, 1] - b[:, 3] * 0.5
                boxes[:, 2] = b[:, 0] + b[:, 2] * 0.5
                boxes[:, 3] = b[:, 1] + b[:, 3] * 0.5
                sc = scores[mask]
                for idx in _nms_xyxy(boxes, sc, iou_threshold):
                    x1 = max(0.0, min((float(boxes[idx, 0]) - left) / scale, float(orig_w)))
                    y1 = max(0.0, min((float(boxes[idx, 1]) - top) / scale, float(orig_h)))
                    x2 = max(0.0, min((float(boxes[idx, 2]) - left) / scale, float(orig_w)))
                    y2 = max(0.0, min((float(boxes[idx, 3]) - top) / scale, float(orig_h)))
                    if x2 <= x1 or y2 <= y1:
                        continue
                    med_m, p10_m = sample_box_distance_m(depth_map_m, x1, y1, x2, y2)
                    persons.append(PersonWithDepth(x1, y1, x2, y2, float(sc[idx]), med_m, p10_m))

        persons.sort(key=lambda p: p.distance_m)
        return persons, det_ms
