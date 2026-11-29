"""YOLOv8n person detection client & I/O format benchmark for OpenVINO Model Server (OVMS).

Targets the GPU-backed OVMS instance (e.g. 192.168.20.210:8000 / :9000) serving
`yolov8n` (FP16, input (1, 3, 320, 320), output (1, 84, 2100)).

Supported wire & I/O formats:
- kserve-grpc            : KServe v2 gRPC (:9000), raw binary FP16 in/out
- kserve-grpc-gzip       : KServe v2 gRPC (:9000), raw binary FP16 in/out with gzip compression
- kserve-rest-bin-bin    : KServe v2 REST (:8000), binary FP16 input + binary FP16 output
- kserve-rest-bin-json   : KServe v2 REST (:8000), binary FP16 input + JSON output
- kserve-rest-json-bin   : KServe v2 REST (:8000), JSON input + binary FP16 output
- kserve-rest-json-json  : KServe v2 REST (:8000), JSON input + JSON output
- tfs-rest-inputs        : TensorFlow Serving v1 REST (:8000), JSON `inputs` format
- tfs-rest-instances     : TensorFlow Serving v1 REST (:8000), JSON `instances` format
- kserve-rest-jpeg       : KServe v2 REST (:8000), JPEG BYTES input (capability probe)
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Iterable, Sequence

import cv2
import numpy as np
import requests

COCO_PERSON_CLASS_ID = 0

COCO_CLASSES = (
    "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat",
    "traffic light", "fire hydrant", "stop sign", "parking meter", "bench", "bird", "cat",
    "dog", "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe", "backpack",
    "umbrella", "handbag", "tie", "suitcase", "frisbee", "skis", "snowboard", "sports ball",
    "kite", "baseball bat", "baseball glove", "skateboard", "surfboard", "tennis racket",
    "bottle", "wine glass", "cup", "fork", "knife", "spoon", "bowl", "banana", "apple",
    "sandwich", "orange", "broccoli", "carrot", "hot dog", "pizza", "donut", "cake", "chair",
    "couch", "potted plant", "bed", "dining table", "toilet", "tv", "laptop", "mouse",
    "remote", "keyboard", "cell phone", "microwave", "oven", "toaster", "sink",
    "refrigerator", "book", "clock", "vase", "scissors", "teddy bear", "hair drier",
    "toothbrush",
)

OVMS_DTYPE_TO_NUMPY: dict[str, np.dtype] = {
    "FP16": np.dtype(np.float16),
    "FP32": np.dtype(np.float32),
    "FP64": np.dtype(np.float64),
    "UINT8": np.dtype(np.uint8),
    "INT32": np.dtype(np.int32),
    "INT64": np.dtype(np.int64),
}

NUMPY_TO_OVMS_DTYPE: dict[np.dtype, str] = {v: k for k, v in OVMS_DTYPE_TO_NUMPY.items()}

ALL_PROTOCOLS: tuple[str, ...] = (
    "kserve-grpc",
    "kserve-grpc-deflate",
    "kserve-grpc-gzip",
    "kserve-rest-bin-bin",
    "kserve-rest-bin-json",
    "kserve-rest-json-bin",
    "kserve-rest-json-json",
    "tfs-rest-inputs",
    "tfs-rest-instances",
    "kserve-rest-jpeg",
)


@dataclass(frozen=True)
class Detection:
    x1: float
    y1: float
    x2: float
    y2: float
    confidence: float
    class_id: int
    label: str

    @property
    def width(self) -> float:
        return max(0.0, self.x2 - self.x1)

    @property
    def height(self) -> float:
        return max(0.0, self.y2 - self.y1)

    @property
    def center(self) -> tuple[float, float]:
        return ((self.x1 + self.x2) * 0.5, (self.y1 + self.y2) * 0.5)

    def to_dict(self) -> dict:
        return {
            "x1": round(self.x1, 2),
            "y1": round(self.y1, 2),
            "x2": round(self.x2, 2),
            "y2": round(self.y2, 2),
            "confidence": round(self.confidence, 4),
            "class_id": self.class_id,
            "label": self.label,
        }


@dataclass(frozen=True)
class InferenceTimings:
    preprocess_ms: float
    serialize_ms: float
    roundtrip_ms: float
    deserialize_ms: float
    postprocess_ms: float
    request_bytes: int = 0
    response_bytes: int = 0

    @property
    def inference_ms(self) -> float:
        return self.serialize_ms + self.roundtrip_ms + self.deserialize_ms

    @property
    def total_ms(self) -> float:
        return self.preprocess_ms + self.inference_ms + self.postprocess_ms


@dataclass(frozen=True)
class LetterboxTransform:
    scale: float
    pad_x: float
    pad_y: float
    orig_h: int
    orig_w: int
    input_size: int


def letterbox_preprocess(
    image_bgr: np.ndarray,
    input_size: int = 320,
    dtype: np.dtype | type = np.float16,
    pad_color: tuple[int, int, int] = (114, 114, 114),
    layout: str = "NCHW",
    direct_resize: bool = False,
) -> tuple[np.ndarray, LetterboxTransform]:
    """Resize and format image_bgr for NCHW (RGB) or NHWC (BGR) models."""
    orig_h, orig_w = image_bgr.shape[:2]
    np_dtype = np.dtype(dtype)

    if direct_resize:
        resized = (
            cv2.resize(image_bgr, (input_size, input_size), interpolation=cv2.INTER_LINEAR)
            if (orig_w, orig_h) != (input_size, input_size)
            else image_bgr
        )
        if layout == "NHWC":
            if np_dtype == np.uint8:
                tensor = np.ascontiguousarray(resized[None, ...], dtype=np.uint8)
            else:
                tensor = np.ascontiguousarray(
                    resized[None, ...].astype(np_dtype) * np_dtype.type(1.0 / 255.0)
                )
        else:
            rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB)
            if np_dtype == np.uint8:
                tensor = np.ascontiguousarray(np.transpose(rgb, (2, 0, 1))[None, ...], dtype=np.uint8)
            else:
                chw = np.transpose(rgb, (2, 0, 1)).astype(np.float32) * (1.0 / 255.0)
                tensor = np.ascontiguousarray(chw[None, ...], dtype=np_dtype)
        return tensor, LetterboxTransform(
            scale=1.0,
            pad_x=0.0,
            pad_y=0.0,
            orig_h=orig_h,
            orig_w=orig_w,
            input_size=input_size,
        )

    scale = min(input_size / orig_h, input_size / orig_w)
    new_w = int(round(orig_w * scale))
    new_h = int(round(orig_h * scale))

    pad_w = (input_size - new_w) / 2.0
    pad_h = (input_size - new_h) / 2.0

    resized = (
        cv2.resize(image_bgr, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
        if (orig_w, orig_h) != (new_w, new_h)
        else image_bgr
    )

    top = int(round(pad_h - 0.1))
    bottom = int(round(pad_h + 0.1))
    left = int(round(pad_w - 0.1))
    right = int(round(pad_w + 0.1))

    padded = cv2.copyMakeBorder(
        resized, top, bottom, left, right, cv2.BORDER_CONSTANT, value=pad_color
    )
    if layout == "NHWC":
        if np_dtype == np.uint8:
            tensor = np.ascontiguousarray(padded[None, ...], dtype=np.uint8)
        else:
            tensor = np.ascontiguousarray(
                padded[None, ...].astype(np.float32) * (1.0 / 255.0), dtype=np_dtype
            )
    else:
        rgb = cv2.cvtColor(padded, cv2.COLOR_BGR2RGB)
        if np_dtype == np.uint8:
            chw = np.transpose(rgb, (2, 0, 1))
            tensor = np.ascontiguousarray(chw[None, ...], dtype=np.uint8)
        else:
            chw = np.transpose(rgb, (2, 0, 1)).astype(np.float32) * (1.0 / 255.0)
            tensor = np.ascontiguousarray(chw[None, ...], dtype=np_dtype)

    return tensor, LetterboxTransform(
        scale=scale,
        pad_x=float(left),
        pad_y=float(top),
        orig_h=orig_h,
        orig_w=orig_w,
        input_size=input_size,
    )


def _xywh_to_xyxy(boxes: np.ndarray) -> np.ndarray:
    out = np.empty_like(boxes)
    out[:, 0] = boxes[:, 0] - boxes[:, 2] * 0.5
    out[:, 1] = boxes[:, 1] - boxes[:, 3] * 0.5
    out[:, 2] = boxes[:, 0] + boxes[:, 2] * 0.5
    out[:, 3] = boxes[:, 1] + boxes[:, 3] * 0.5
    return out


def _nms_xyxy(boxes: np.ndarray, scores: np.ndarray, iou_threshold: float) -> list[int]:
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


def _unscale_box(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    transform: LetterboxTransform,
) -> tuple[float, float, float, float]:
    ux1 = max(0.0, min((x1 - transform.pad_x) / transform.scale, float(transform.orig_w)))
    uy1 = max(0.0, min((y1 - transform.pad_y) / transform.scale, float(transform.orig_h)))
    ux2 = max(0.0, min((x2 - transform.pad_x) / transform.scale, float(transform.orig_w)))
    uy2 = max(0.0, min((y2 - transform.pad_y) / transform.scale, float(transform.orig_h)))
    return ux1, uy1, ux2, uy2


def decode_yolov8_output(
    raw_output: np.ndarray,
    transform: LetterboxTransform,
    conf_threshold: float = 0.25,
    iou_threshold: float = 0.45,
    target_classes: Iterable[int] | None = (COCO_PERSON_CLASS_ID,),
    class_names: Sequence[str] = COCO_CLASSES,
) -> list[Detection]:
    """Decode YOLOv8 output tensor into image-space Detection objects.

    Supports:
    - Raw anchor-free YOLOv8 output: (1, 4+C, M) e.g. (1, 84, 2100) for 320x320
    - End-to-end NMS-free output: (1, N, 6) -> [x1, y1, x2, y2, conf, cls]
    """
    arr = np.asarray(raw_output, dtype=np.float32)

    # Case 0: OpenVINO SSD DetectionOutput (1, 1, N, 7):
    # [image_id, label_id (1=person in coco_91cl_bkgr), conf, xmin, ymin, xmax, ymax]
    if arr.ndim == 4 and arr.shape[3] == 7:
        rows = arr.reshape(-1, 7)
        allowed = set(target_classes) if target_classes is not None else None
        detections: list[Detection] = []
        for row in rows:
            score = float(row[2])
            if score < conf_threshold:
                continue
            ssd_cls = int(round(float(row[1])))
            if ssd_cls <= 0:
                continue
            # COCO 91-class with background=0 has person at label_id=1
            if allowed is not None:
                if COCO_PERSON_CLASS_ID in allowed and ssd_cls == 1:
                    cls_id = COCO_PERSON_CLASS_ID
                    label = "person"
                elif ssd_cls in allowed:
                    cls_id = ssd_cls
                    label = str(ssd_cls)
                else:
                    continue
            else:
                cls_id = 0 if ssd_cls == 1 else ssd_cls
                label = "person" if ssd_cls == 1 else str(ssd_cls)
            x1 = max(0.0, min(float(row[3]) * transform.orig_w, float(transform.orig_w)))
            y1 = max(0.0, min(float(row[4]) * transform.orig_h, float(transform.orig_h)))
            x2 = max(0.0, min(float(row[5]) * transform.orig_w, float(transform.orig_w)))
            y2 = max(0.0, min(float(row[6]) * transform.orig_h, float(transform.orig_h)))
            if x2 <= x1 or y2 <= y1:
                continue
            detections.append(Detection(x1, y1, x2, y2, score, cls_id, label))
        detections.sort(key=lambda d: d.confidence, reverse=True)
        return detections

    if arr.ndim == 3 and arr.shape[0] == 1:
        arr = arr[0]

    allowed = set(target_classes) if target_classes is not None else None
    detections: list[Detection] = []

    # Case 1: End-to-end (N, 6)
    if arr.ndim == 2 and arr.shape[1] == 6:
        for row in arr:
            score = float(row[4])
            if score < conf_threshold:
                continue
            cls_id = int(round(float(row[5])))
            if allowed is not None and cls_id not in allowed:
                continue
            x1, y1, x2, y2 = _unscale_box(
                float(row[0]), float(row[1]), float(row[2]), float(row[3]), transform
            )
            if x2 <= x1 or y2 <= y1:
                continue
            label = class_names[cls_id] if 0 <= cls_id < len(class_names) else str(cls_id)
            detections.append(Detection(x1, y1, x2, y2, score, cls_id, label))
        detections.sort(key=lambda d: d.confidence, reverse=True)
        return detections

    # Case 2: Raw YOLOv8 (4 + num_classes, num_anchors)
    if arr.ndim == 2 and arr.shape[0] >= 5:
        preds = arr.T  # (num_anchors, 4 + C)
        class_scores = preds[:, 4:]
        cls_ids = np.argmax(class_scores, axis=1)
        scores = class_scores[np.arange(len(preds)), cls_ids]

        mask = scores >= conf_threshold
        if allowed is not None:
            mask &= np.isin(cls_ids, list(allowed))

        if not np.any(mask):
            return []

        boxes_xyxy = _xywh_to_xyxy(preds[mask, :4])
        scores = scores[mask]
        cls_ids = cls_ids[mask]

        for cls_id in np.unique(cls_ids):
            cls_mask = cls_ids == cls_id
            cls_boxes = boxes_xyxy[cls_mask]
            cls_scores = scores[cls_mask]
            keep = _nms_xyxy(cls_boxes, cls_scores, iou_threshold)
            label = (
                class_names[int(cls_id)]
                if 0 <= int(cls_id) < len(class_names)
                else str(int(cls_id))
            )
            for idx in keep:
                x1, y1, x2, y2 = _unscale_box(
                    float(cls_boxes[idx, 0]),
                    float(cls_boxes[idx, 1]),
                    float(cls_boxes[idx, 2]),
                    float(cls_boxes[idx, 3]),
                    transform,
                )
                if x2 <= x1 or y2 <= y1:
                    continue
                detections.append(
                    Detection(x1, y1, x2, y2, float(cls_scores[idx]), int(cls_id), label)
                )
        detections.sort(key=lambda d: d.confidence, reverse=True)
        return detections

    raise ValueError(f"Unsupported YOLOv8 output tensor shape: {raw_output.shape}")


def draw_detections(image_bgr: np.ndarray, detections: Sequence[Detection]) -> np.ndarray:
    """Return a copy of image_bgr with bounding boxes and labels drawn."""
    canvas = image_bgr.copy()
    for det in detections:
        p1 = (int(round(det.x1)), int(round(det.y1)))
        p2 = (int(round(det.x2)), int(round(det.y2)))
        color = (0, 220, 0) if det.class_id == COCO_PERSON_CLASS_ID else (255, 165, 0)
        cv2.rectangle(canvas, p1, p2, color, 2)
        text = f"{det.label} {det.confidence:.2f}"
        (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 0.55, 1)
        label_y = max(p1[1] - 6, th + 4)
        cv2.rectangle(
            canvas,
            (p1[0], label_y - th - 4),
            (p1[0] + tw + 4, label_y + 2),
            color,
            cv2.FILLED,
        )
        cv2.putText(
            canvas,
            text,
            (p1[0] + 2, label_y - 2),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.55,
            (0, 0, 0),
            1,
            cv2.LINE_AA,
        )
    return canvas


def build_kserve_binary_request(
    input_name: str,
    output_name: str,
    tensor: np.ndarray,
    binary_output: bool = True,
) -> tuple[bytes, int]:
    """Build KServe v2 binary-extension REST body and header length."""
    ovms_dtype = NUMPY_TO_OVMS_DTYPE[np.dtype(tensor.dtype)]
    raw_bytes = tensor.tobytes()
    header = {
        "inputs": [
            {
                "name": input_name,
                "shape": list(tensor.shape),
                "datatype": ovms_dtype,
                "parameters": {"binary_data_size": len(raw_bytes)},
            }
        ],
        "outputs": [
            {
                "name": output_name,
                "parameters": {"binary_data": binary_output},
            }
        ],
    }
    header_bytes = json.dumps(header, separators=(",", ":")).encode("utf-8")
    return header_bytes + raw_bytes, len(header_bytes)


def parse_kserve_response(
    content: bytes,
    header_len_str: str | None,
    default_dtype: np.dtype = np.dtype(np.float16),
) -> np.ndarray:
    """Parse KServe v2 REST response (either binary-extension or JSON)."""
    if header_len_str is not None:
        header_len = int(header_len_str)
        resp_meta = json.loads(content[:header_len].decode("utf-8"))
        out_meta = resp_meta["outputs"][0]
        shape = out_meta["shape"]
        out_dtype = OVMS_DTYPE_TO_NUMPY.get(out_meta.get("datatype", ""), default_dtype)
        raw_out = content[header_len:]
        return np.frombuffer(raw_out, dtype=out_dtype).reshape(shape)

    resp_json = json.loads(content.decode("utf-8"))
    out_meta = resp_json["outputs"][0]
    out_dtype = OVMS_DTYPE_TO_NUMPY.get(out_meta.get("datatype", ""), default_dtype)
    return np.asarray(out_meta["data"], dtype=out_dtype).reshape(out_meta["shape"])


class OvmsYolov8PersonDetector:
    """Client for running YOLOv8n person detection against OpenVINO Model Server."""

    def __init__(
        self,
        host: str = "192.168.20.210",
        rest_port: int = 8000,
        grpc_port: int = 9000,
        model_name: str = "yolov8n",
        protocol: str = "kserve-grpc",
        input_size: int | None = None,
        input_dtype: str | None = None,
        conf_threshold: float = 0.25,
        iou_threshold: float = 0.45,
        target_classes: Iterable[int] | None = (COCO_PERSON_CLASS_ID,),
        timeout: float = 30.0,
    ) -> None:
        self.host = host
        self.rest_port = rest_port
        self.grpc_port = grpc_port
        self.model_name = model_name
        self.protocol = protocol
        self._explicit_input_size = input_size
        self._explicit_input_dtype = input_dtype
        self.conf_threshold = conf_threshold
        self.iou_threshold = iou_threshold
        self.target_classes = tuple(target_classes) if target_classes is not None else None
        self.timeout = timeout

        self._base_url = f"http://{host}:{rest_port}"
        self._session = requests.Session()
        self._input_name: str | None = None
        self._output_name: str | None = None
        self._input_dtype: str | None = input_dtype
        self._output_dtype: str | None = None
        self._input_size: int | None = input_size
        self._input_layout: str = "NCHW"
        self._is_ssd_output: bool = False
        self._grpc_client = None

    @property
    def input_size(self) -> int:
        if self._input_size is None:
            self.get_model_metadata()
        return self._input_size or 320

    @property
    def input_np_dtype(self) -> np.dtype:
        if self._input_dtype is None:
            self.get_model_metadata()
        return OVMS_DTYPE_TO_NUMPY[self._input_dtype or "FP16"]

    def is_ready(self) -> bool:
        resp = self._session.get(f"{self._base_url}/v2/health/ready", timeout=self.timeout)
        return resp.status_code == 200

    def get_config_status(self) -> dict:
        resp = self._session.get(f"{self._base_url}/v1/config", timeout=self.timeout)
        resp.raise_for_status()
        return resp.json()

    def get_model_metadata(self) -> dict:
        resp = self._session.get(
            f"{self._base_url}/v2/models/{self.model_name}", timeout=self.timeout
        )
        resp.raise_for_status()
        meta = resp.json()
        if meta.get("inputs"):
            inp = meta["inputs"][0]
            self._input_name = inp["name"]
            if self._explicit_input_dtype is None and inp.get("datatype"):
                self._input_dtype = inp["datatype"]
            shape = inp.get("shape", [])
            if len(shape) == 4:
                if int(shape[3]) == 3 and int(shape[1]) != 3:
                    self._input_layout = "NHWC"
                    if self._explicit_input_size is None:
                        self._input_size = int(shape[1])
                else:
                    self._input_layout = "NCHW"
                    if self._explicit_input_size is None:
                        self._input_size = int(shape[2])
        if meta.get("outputs"):
            out = meta["outputs"][0]
            self._output_name = out["name"]
            if out.get("datatype"):
                self._output_dtype = out["datatype"]
            out_shape = out.get("shape", [])
            self._is_ssd_output = len(out_shape) == 4 and int(out_shape[-1]) == 7
        return meta

    def _ensure_metadata(self) -> tuple[str, str, str, str]:
        if self._input_name is None or self._output_name is None or self._input_dtype is None:
            self.get_model_metadata()
        assert self._input_name is not None and self._output_name is not None
        return (
            self._input_name,
            self._output_name,
            self._input_dtype or "FP16",
            self._output_dtype or "FP16",
        )

    def _infer_kserve_rest_bin(
        self, tensor: np.ndarray, binary_output: bool
    ) -> tuple[np.ndarray, float, float, float, int, int]:
        input_name, output_name, _, out_dtype_str = self._ensure_metadata()
        t0 = time.perf_counter()
        body, header_len = build_kserve_binary_request(
            input_name, output_name, tensor, binary_output=binary_output
        )
        t1 = time.perf_counter()
        resp = self._session.post(
            f"{self._base_url}/v2/models/{self.model_name}/infer",
            data=body,
            headers={
                "Content-Type": "application/octet-stream",
                "Inference-Header-Content-Length": str(header_len),
            },
            timeout=self.timeout,
        )
        t2 = time.perf_counter()
        resp.raise_for_status()
        arr = parse_kserve_response(
            resp.content,
            resp.headers.get("Inference-Header-Content-Length"),
            default_dtype=OVMS_DTYPE_TO_NUMPY.get(out_dtype_str, np.dtype(np.float16)),
        )
        t3 = time.perf_counter()
        return (
            arr,
            (t1 - t0) * 1000.0,
            (t2 - t1) * 1000.0,
            (t3 - t2) * 1000.0,
            len(body),
            len(resp.content),
        )

    def _infer_kserve_rest_json(
        self, tensor: np.ndarray, binary_output: bool
    ) -> tuple[np.ndarray, float, float, float, int, int]:
        input_name, output_name, _, out_dtype_str = self._ensure_metadata()
        ovms_dtype = NUMPY_TO_OVMS_DTYPE[np.dtype(tensor.dtype)]
        t0 = time.perf_counter()
        payload = {
            "inputs": [
                {
                    "name": input_name,
                    "shape": list(tensor.shape),
                    "datatype": ovms_dtype,
                    "data": tensor.ravel().tolist(),
                }
            ],
            "outputs": [
                {
                    "name": output_name,
                    "parameters": {"binary_data": binary_output},
                }
            ],
        }
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        t1 = time.perf_counter()
        resp = self._session.post(
            f"{self._base_url}/v2/models/{self.model_name}/infer",
            data=body,
            headers={"Content-Type": "application/json"},
            timeout=self.timeout,
        )
        t2 = time.perf_counter()
        resp.raise_for_status()
        arr = parse_kserve_response(
            resp.content,
            resp.headers.get("Inference-Header-Content-Length"),
            default_dtype=OVMS_DTYPE_TO_NUMPY.get(out_dtype_str, np.dtype(np.float16)),
        )
        t3 = time.perf_counter()
        return (
            arr,
            (t1 - t0) * 1000.0,
            (t2 - t1) * 1000.0,
            (t3 - t2) * 1000.0,
            len(body),
            len(resp.content),
        )

    def _infer_tfs_rest(
        self, tensor: np.ndarray, style: str
    ) -> tuple[np.ndarray, float, float, float, int, int]:
        input_name, _, _, _ = self._ensure_metadata()
        t0 = time.perf_counter()
        if style == "inputs":
            payload = {"inputs": {input_name: tensor.tolist()}}
        elif style == "instances":
            payload = {"instances": [{input_name: tensor[0].tolist()}]}
        else:
            raise ValueError(f"Unknown TFS style: {style}")
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        t1 = time.perf_counter()
        resp = self._session.post(
            f"{self._base_url}/v1/models/{self.model_name}:predict",
            data=body,
            headers={"Content-Type": "application/json"},
            timeout=self.timeout,
        )
        t2 = time.perf_counter()
        resp.raise_for_status()
        parsed = resp.json()
        if "outputs" in parsed:
            outputs = parsed["outputs"]
            if isinstance(outputs, dict):
                outputs = next(iter(outputs.values()))
        else:
            outputs = parsed["predictions"]
        arr = np.asarray(outputs, dtype=np.float32)
        t3 = time.perf_counter()
        return (
            arr,
            (t1 - t0) * 1000.0,
            (t2 - t1) * 1000.0,
            (t3 - t2) * 1000.0,
            len(body),
            len(resp.content),
        )

    def _infer_kserve_grpc(
        self, tensor: np.ndarray, compression: str | None = None
    ) -> tuple[np.ndarray, float, float, float, int, int]:
        try:
            import tritonclient.grpc as grpcclient
        except ImportError as exc:
            raise RuntimeError(
                "gRPC mode requires 'tritonclient[grpc]'. "
                "Install with: pip install 'tritonclient[grpc]'"
            ) from exc

        input_name, output_name, _, _ = self._ensure_metadata()
        ovms_dtype = NUMPY_TO_OVMS_DTYPE[np.dtype(tensor.dtype)]
        if self._grpc_client is None:
            self._grpc_client = grpcclient.InferenceServerClient(
                url=f"{self.host}:{self.grpc_port}"
            )
        t0 = time.perf_counter()
        infer_input = grpcclient.InferInput(input_name, list(tensor.shape), ovms_dtype)
        infer_input.set_data_from_numpy(tensor)
        infer_output = grpcclient.InferRequestedOutput(output_name)
        t1 = time.perf_counter()
        result = self._grpc_client.infer(
            model_name=self.model_name,
            inputs=[infer_input],
            outputs=[infer_output],
            compression_algorithm=compression,
        )
        t2 = time.perf_counter()
        arr = result.as_numpy(output_name)
        t3 = time.perf_counter()
        return (
            arr,
            (t1 - t0) * 1000.0,
            (t2 - t1) * 1000.0,
            (t3 - t2) * 1000.0,
            tensor.nbytes,
            arr.nbytes,
        )

    def _infer_kserve_rest_jpeg(
        self, image_bgr: np.ndarray
    ) -> tuple[np.ndarray, float, float, float, int, int]:
        """Probe OVMS binary JPEG input support (BYTES tensor)."""
        input_name, output_name, _, out_dtype_str = self._ensure_metadata()
        t0 = time.perf_counter()
        ok, enc = cv2.imencode(".jpg", image_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
        if not ok:
            raise RuntimeError("Failed to encode JPEG")
        jpg_bytes = enc.tobytes()
        # KServe v2 BYTES binary framing: 4-byte little-endian length prefix + bytes
        framed = len(jpg_bytes).to_bytes(4, "little") + jpg_bytes
        header = {
            "inputs": [
                {
                    "name": input_name,
                    "shape": [1],
                    "datatype": "BYTES",
                    "parameters": {"binary_data_size": len(framed)},
                }
            ],
            "outputs": [
                {
                    "name": output_name,
                    "parameters": {"binary_data": True},
                }
            ],
        }
        header_bytes = json.dumps(header, separators=(",", ":")).encode("utf-8")
        body = header_bytes + framed
        t1 = time.perf_counter()
        resp = self._session.post(
            f"{self._base_url}/v2/models/{self.model_name}/infer",
            data=body,
            headers={
                "Content-Type": "application/octet-stream",
                "Inference-Header-Content-Length": str(len(header_bytes)),
            },
            timeout=self.timeout,
        )
        t2 = time.perf_counter()
        resp.raise_for_status()
        arr = parse_kserve_response(
            resp.content,
            resp.headers.get("Inference-Header-Content-Length"),
            default_dtype=OVMS_DTYPE_TO_NUMPY.get(out_dtype_str, np.dtype(np.float16)),
        )
        t3 = time.perf_counter()
        return (
            arr,
            (t1 - t0) * 1000.0,
            (t2 - t1) * 1000.0,
            (t3 - t2) * 1000.0,
            len(body),
            len(resp.content),
        )

    def infer_raw_timed(
        self, tensor: np.ndarray, image_bgr: np.ndarray | None = None
    ) -> tuple[np.ndarray, float, float, float, int, int]:
        if self.protocol == "kserve-grpc":
            return self._infer_kserve_grpc(tensor, compression=None)
        if self.protocol == "kserve-grpc-deflate":
            return self._infer_kserve_grpc(tensor, compression="deflate")
        if self.protocol == "kserve-grpc-gzip":
            return self._infer_kserve_grpc(tensor, compression="gzip")
        if self.protocol == "kserve-rest-bin-bin":
            return self._infer_kserve_rest_bin(tensor, binary_output=True)
        if self.protocol == "kserve-rest-bin-json":
            return self._infer_kserve_rest_bin(tensor, binary_output=False)
        if self.protocol == "kserve-rest-json-bin":
            return self._infer_kserve_rest_json(tensor, binary_output=True)
        if self.protocol == "kserve-rest-json-json":
            return self._infer_kserve_rest_json(tensor, binary_output=False)
        if self.protocol == "tfs-rest-inputs":
            return self._infer_tfs_rest(tensor, style="inputs")
        if self.protocol == "tfs-rest-instances":
            return self._infer_tfs_rest(tensor, style="instances")
        if self.protocol == "kserve-rest-jpeg":
            if image_bgr is None:
                raise ValueError("image_bgr is required for kserve-rest-jpeg")
            return self._infer_kserve_rest_jpeg(image_bgr)
        raise ValueError(f"Unknown protocol: {self.protocol!r}")

    def detect(self, image_bgr: np.ndarray) -> tuple[list[Detection], InferenceTimings]:
        self._ensure_metadata()
        t0 = time.perf_counter()
        tensor, transform = letterbox_preprocess(
            image_bgr,
            input_size=self.input_size,
            dtype=self.input_np_dtype,
            layout=self._input_layout,
            direct_resize=self._is_ssd_output,
        )
        t1 = time.perf_counter()
        jpeg_src = tensor[0] if (self._input_layout == "NHWC" and tensor.dtype == np.uint8) else image_bgr
        raw_output, ser_ms, rtt_ms, deser_ms, req_bytes, resp_bytes = self.infer_raw_timed(
            tensor, image_bgr=jpeg_src
        )
        t2 = time.perf_counter()
        detections = decode_yolov8_output(
            raw_output,
            transform=transform,
            conf_threshold=self.conf_threshold,
            iou_threshold=self.iou_threshold,
            target_classes=self.target_classes,
        )
        t3 = time.perf_counter()
        return detections, InferenceTimings(
            preprocess_ms=(t1 - t0) * 1000.0,
            serialize_ms=ser_ms,
            roundtrip_ms=rtt_ms,
            deserialize_ms=deser_ms,
            postprocess_ms=(t3 - t2) * 1000.0,
            request_bytes=req_bytes,
            response_bytes=resp_bytes,
        )
