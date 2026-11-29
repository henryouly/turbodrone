"""Person detection (YOLO26n) and full-body appearance Re-ID (OMZ OSNet-LCT) via OVMS."""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from ovms_client import OvmsBinaryClient

COCO_PERSON_CLASS_ID = 0


@dataclass(frozen=True)
class PersonBox:
    x1: float
    y1: float
    x2: float
    y2: float
    confidence: float

    @property
    def width(self) -> float:
        return max(0.0, self.x2 - self.x1)

    @property
    def height(self) -> float:
        return max(0.0, self.y2 - self.y1)

    @property
    def area(self) -> float:
        return self.width * self.height

    def as_tuple(self) -> tuple[float, float, float, float]:
        return (self.x1, self.y1, self.x2, self.y2)

    def to_list(self) -> list[float]:
        return [round(self.x1, 2), round(self.y1, 2), round(self.x2, 2), round(self.y2, 2)]


def l2_normalize(vec: np.ndarray) -> np.ndarray:
    arr = np.asarray(vec, dtype=np.float32).reshape(-1)
    norm = float(np.linalg.norm(arr))
    if norm < 1e-12:
        return arr
    return arr / norm


def _letterbox_yolo(
    image_bgr: np.ndarray, input_size: int = 640
) -> tuple[np.ndarray, float, float, float]:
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
        resized, top, bottom, left, right, cv2.BORDER_CONSTANT, value=(114, 114, 114)
    )
    rgb = cv2.cvtColor(padded, cv2.COLOR_BGR2RGB)
    tensor = np.ascontiguousarray(
        (np.transpose(rgb, (2, 0, 1)).astype(np.float32) / 255.0)[None, ...],
        dtype=np.float32,
    )
    return tensor, scale, float(left), float(top)


class Yolo26PersonDetector:
    """OVMS client for YOLO26n end-to-end (1, 300, 6) person detection."""

    def __init__(
        self,
        ovms: OvmsBinaryClient,
        model_name: str = "yolo26n",
        input_size: int = 640,
        conf_threshold: float = 0.30,
    ) -> None:
        self.ovms = ovms
        self.model_name = model_name
        self.input_size = input_size
        self.conf_threshold = conf_threshold

    def detect(self, image_bgr: np.ndarray) -> list[PersonBox]:
        orig_h, orig_w = image_bgr.shape[:2]
        tensor, scale, pad_x, pad_y = _letterbox_yolo(image_bgr, self.input_size)
        outputs = self.ovms.infer(self.model_name, tensor)
        raw = next(iter(outputs.values()))
        if raw.ndim == 3 and raw.shape[0] == 1:
            raw = raw[0]

        persons: list[PersonBox] = []
        if raw.ndim == 2 and raw.shape[1] == 6:
            for row in raw:
                score = float(row[4])
                cls_id = int(round(float(row[5])))
                if score < self.conf_threshold or cls_id != COCO_PERSON_CLASS_ID:
                    continue
                x1 = max(0.0, min((float(row[0]) - pad_x) / scale, float(orig_w)))
                y1 = max(0.0, min((float(row[1]) - pad_y) / scale, float(orig_h)))
                x2 = max(0.0, min((float(row[2]) - pad_x) / scale, float(orig_w)))
                y2 = max(0.0, min((float(row[3]) - pad_y) / scale, float(orig_h)))
                if x2 > x1 and y2 > y1:
                    persons.append(PersonBox(x1, y1, x2, y2, score))

        persons.sort(key=lambda p: p.confidence, reverse=True)
        return persons


class PersonReidEmbedder:
    """OVMS client for OpenVINO OMZ person-reidentification-retail-0287 (256-D)."""

    def __init__(
        self,
        ovms: OvmsBinaryClient,
        model_name: str = "person_reid",
        input_size: tuple[int, int] = (128, 256),  # (W, H)
    ) -> None:
        self.ovms = ovms
        self.model_name = model_name
        self.input_size = input_size

    def embed_crop(self, crop_bgr: np.ndarray) -> np.ndarray:
        """Extract an L2-normalized 256-D appearance embedding from a BGR person crop."""
        if crop_bgr.size == 0:
            raise ValueError("Cannot embed empty person crop")
        resized = cv2.resize(crop_bgr, self.input_size, interpolation=cv2.INTER_LINEAR)
        # OMZ person-reidentification-retail-0287 expects BGR float32 in [0, 255], NCHW
        tensor = np.ascontiguousarray(
            np.transpose(resized, (2, 0, 1)).astype(np.float32)[None, ...],
            dtype=np.float32,
        )
        outputs = self.ovms.infer(self.model_name, tensor)
        raw = next(iter(outputs.values()))
        return l2_normalize(raw)

    def embed_box(self, image_bgr: np.ndarray, box: PersonBox) -> np.ndarray | None:
        h, w = image_bgr.shape[:2]
        x1 = max(0, int(np.floor(box.x1)))
        y1 = max(0, int(np.floor(box.y1)))
        x2 = min(w, int(np.ceil(box.x2)))
        y2 = min(h, int(np.ceil(box.y2)))
        if (x2 - x1) < 16 or (y2 - y1) < 32:
            return None
        return self.embed_crop(image_bgr[y1:y2, x1:x2])
