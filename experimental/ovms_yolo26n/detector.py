"""On-device YOLO26n person detection client for OpenVINO Model Server (OVMS).

Supports:
- KServe v2 REST (binary data extension — fast, avoids JSON float serialization overhead)
- KServe v2 REST (standard JSON)
- TensorFlow Serving v1 REST (:predict)
- KServe v2 gRPC (optional, if tritonclient[grpc] is installed)

Handles both YOLO26 end-to-end (NMS-free) outputs of shape (1, N, 6)
([x1, y1, x2, y2, score, class_id]) and standard YOLO raw outputs of shape
(1, 4 + num_classes, num_anchors) with automatic NMS fallback.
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
    inference_ms: float
    postprocess_ms: float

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
    input_size: int = 640,
    pad_color: tuple[int, int, int] = (114, 114, 114),
) -> tuple[np.ndarray, LetterboxTransform]:
    """Resize with aspect-ratio-preserving letterbox padding and normalize to NCHW float32."""
    orig_h, orig_w = image_bgr.shape[:2]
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
    rgb = cv2.cvtColor(padded, cv2.COLOR_BGR2RGB)
    chw = np.transpose(rgb, (2, 0, 1)).astype(np.float32) / 255.0
    tensor = np.ascontiguousarray(chw[None, ...], dtype=np.float32)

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


def decode_yolo26_output(
    raw_output: np.ndarray,
    transform: LetterboxTransform,
    conf_threshold: float = 0.25,
    iou_threshold: float = 0.45,
    target_classes: Iterable[int] | None = (COCO_PERSON_CLASS_ID,),
    class_names: Sequence[str] = COCO_CLASSES,
) -> list[Detection]:
    """Decode YOLO26n output tensor into image-space Detection objects.

    Supports:
    - End-to-end NMS-free YOLO26 output: (1, N, 6) or (N, 6) -> [x1, y1, x2, y2, conf, cls]
    - Raw anchor-free output (if exported with nms=False/end2end=False): (1, 4+C, M)
    """
    arr = np.asarray(raw_output, dtype=np.float32)
    if arr.ndim == 3 and arr.shape[0] == 1:
        arr = arr[0]

    allowed = set(target_classes) if target_classes is not None else None
    detections: list[Detection] = []

    # Case 1: End-to-end YOLO26 output (N, 6): [x1, y1, x2, y2, score, class_id]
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

    # Case 2: Raw (4 + num_classes, num_anchors) output -> apply class-aware NMS
    if arr.ndim == 2 and arr.shape[0] >= 5:
        preds = arr.T  # (num_anchors, 4 + C)
        boxes_xyxy = _xywh_to_xyxy(preds[:, :4])
        class_scores = preds[:, 4:]
        cls_ids = np.argmax(class_scores, axis=1)
        scores = class_scores[np.arange(len(preds)), cls_ids]

        mask = scores >= conf_threshold
        if allowed is not None:
            mask &= np.isin(cls_ids, list(allowed))

        boxes_xyxy = boxes_xyxy[mask]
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

    raise ValueError(f"Unsupported YOLO26 output tensor shape: {raw_output.shape}")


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


class OvmsYolo26PersonDetector:
    """Client for running YOLO26n person detection against OpenVINO Model Server."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        rest_port: int = 8000,
        grpc_port: int = 9000,
        model_name: str = "yolo26n",
        protocol: str = "kserve-rest-binary",
        input_size: int = 640,
        conf_threshold: float = 0.25,
        iou_threshold: float = 0.45,
        target_classes: Iterable[int] | None = (COCO_PERSON_CLASS_ID,),
        timeout: float = 10.0,
    ) -> None:
        self.host = host
        self.rest_port = rest_port
        self.grpc_port = grpc_port
        self.model_name = model_name
        self.protocol = protocol
        self.input_size = input_size
        self.conf_threshold = conf_threshold
        self.iou_threshold = iou_threshold
        self.target_classes = tuple(target_classes) if target_classes is not None else None
        self.timeout = timeout

        self._base_url = f"http://{host}:{rest_port}"
        self._session = requests.Session()
        self._input_name: str | None = None
        self._output_name: str | None = None
        self._grpc_client = None

    def is_ready(self) -> bool:
        resp = self._session.get(f"{self._base_url}/v2/health/ready", timeout=self.timeout)
        return resp.status_code == 200

    def get_model_metadata(self) -> dict:
        resp = self._session.get(
            f"{self._base_url}/v2/models/{self.model_name}", timeout=self.timeout
        )
        resp.raise_for_status()
        meta = resp.json()
        if meta.get("inputs"):
            self._input_name = meta["inputs"][0]["name"]
        if meta.get("outputs"):
            self._output_name = meta["outputs"][0]["name"]
        return meta

    def _ensure_io_names(self) -> tuple[str, str]:
        if self._input_name is None or self._output_name is None:
            self.get_model_metadata()
        assert self._input_name is not None and self._output_name is not None
        return self._input_name, self._output_name

    def _infer_kserve_rest_binary(self, tensor: np.ndarray) -> np.ndarray:
        input_name, output_name = self._ensure_io_names()
        raw_bytes = tensor.tobytes()
        header = {
            "inputs": [
                {
                    "name": input_name,
                    "shape": list(tensor.shape),
                    "datatype": "FP32",
                    "parameters": {"binary_data_size": len(raw_bytes)},
                }
            ],
            "outputs": [
                {
                    "name": output_name,
                    "parameters": {"binary_data": True},
                }
            ],
        }
        header_bytes = json.dumps(header).encode("utf-8")
        resp = self._session.post(
            f"{self._base_url}/v2/models/{self.model_name}/infer",
            data=header_bytes + raw_bytes,
            headers={
                "Content-Type": "application/octet-stream",
                "Inference-Header-Content-Length": str(len(header_bytes)),
            },
            timeout=self.timeout,
        )
        resp.raise_for_status()

        header_len_str = resp.headers.get("Inference-Header-Content-Length")
        if header_len_str is not None:
            header_len = int(header_len_str)
            resp_meta = json.loads(resp.content[:header_len].decode("utf-8"))
            out_meta = resp_meta["outputs"][0]
            shape = out_meta["shape"]
            raw_out = resp.content[header_len:]
            return np.frombuffer(raw_out, dtype=np.float32).reshape(shape)

        # Fallback if server responded with JSON instead of binary
        resp_json = resp.json()
        out_meta = resp_json["outputs"][0]
        return np.asarray(out_meta["data"], dtype=np.float32).reshape(out_meta["shape"])

    def _infer_kserve_rest_json(self, tensor: np.ndarray) -> np.ndarray:
        input_name, output_name = self._ensure_io_names()
        payload = {
            "inputs": [
                {
                    "name": input_name,
                    "shape": list(tensor.shape),
                    "datatype": "FP32",
                    "data": tensor.ravel().tolist(),
                }
            ],
            "outputs": [{"name": output_name}],
        }
        resp = self._session.post(
            f"{self._base_url}/v2/models/{self.model_name}/infer",
            json=payload,
            timeout=self.timeout,
        )
        resp.raise_for_status()
        out_meta = resp.json()["outputs"][0]
        return np.asarray(out_meta["data"], dtype=np.float32).reshape(out_meta["shape"])

    def _infer_tfs_rest(self, tensor: np.ndarray) -> np.ndarray:
        input_name, _ = self._ensure_io_names()
        payload = {"inputs": {input_name: tensor.tolist()}}
        resp = self._session.post(
            f"{self._base_url}/v1/models/{self.model_name}:predict",
            json=payload,
            timeout=self.timeout,
        )
        resp.raise_for_status()
        body = resp.json()
        outputs = body["outputs"]
        if isinstance(outputs, dict):
            outputs = next(iter(outputs.values()))
        return np.asarray(outputs, dtype=np.float32)

    def _infer_grpc(self, tensor: np.ndarray) -> np.ndarray:
        try:
            import tritonclient.grpc as grpcclient
        except ImportError as exc:
            raise RuntimeError(
                "gRPC mode requires 'tritonclient[grpc]'. "
                "Install with: pip install 'tritonclient[grpc]'"
            ) from exc

        input_name, output_name = self._ensure_io_names()
        if self._grpc_client is None:
            self._grpc_client = grpcclient.InferenceServerClient(
                url=f"{self.host}:{self.grpc_port}"
            )
        infer_input = grpcclient.InferInput(input_name, list(tensor.shape), "FP32")
        infer_input.set_data_from_numpy(tensor)
        infer_output = grpcclient.InferRequestedOutput(output_name)
        result = self._grpc_client.infer(
            model_name=self.model_name,
            inputs=[infer_input],
            outputs=[infer_output],
        )
        return result.as_numpy(output_name)

    def infer_raw(self, tensor: np.ndarray) -> np.ndarray:
        if self.protocol == "kserve-rest-binary":
            return self._infer_kserve_rest_binary(tensor)
        if self.protocol == "kserve-rest":
            return self._infer_kserve_rest_json(tensor)
        if self.protocol == "tfs-rest":
            return self._infer_tfs_rest(tensor)
        if self.protocol == "grpc":
            return self._infer_grpc(tensor)
        raise ValueError(f"Unknown protocol: {self.protocol!r}")

    def detect(self, image_bgr: np.ndarray) -> tuple[list[Detection], InferenceTimings]:
        t0 = time.perf_counter()
        tensor, transform = letterbox_preprocess(image_bgr, input_size=self.input_size)
        t1 = time.perf_counter()
        raw_output = self.infer_raw(tensor)
        t2 = time.perf_counter()
        detections = decode_yolo26_output(
            raw_output,
            transform=transform,
            conf_threshold=self.conf_threshold,
            iou_threshold=self.iou_threshold,
            target_classes=self.target_classes,
        )
        t3 = time.perf_counter()
        return detections, InferenceTimings(
            preprocess_ms=(t1 - t0) * 1000.0,
            inference_ms=(t2 - t1) * 1000.0,
            postprocess_ms=(t3 - t2) * 1000.0,
        )
