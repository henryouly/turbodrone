"""Face detection (SCRFD-500MF), 5-point alignment, quality gating, and ArcFace embedding via OVMS."""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from ovms_client import OvmsBinaryClient
from person_models import l2_normalize

# Canonical InsightFace / ArcFace 112x112 5-point reference landmarks:
# [left_eye, right_eye, nose_tip, left_mouth_corner, right_mouth_corner]
ARCFACE_REF_LANDMARKS = np.array(
    [
        [38.2946, 51.6963],
        [73.5318, 51.5014],
        [56.0252, 71.7366],
        [41.5493, 92.3655],
        [70.7299, 92.2041],
    ],
    dtype=np.float32,
)


@dataclass(frozen=True)
class FaceDetection:
    x1: float
    y1: float
    x2: float
    y2: float
    score: float
    landmarks: np.ndarray  # shape (5, 2) float32 in image coordinates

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
            "bbox": [round(self.x1, 2), round(self.y1, 2), round(self.x2, 2), round(self.y2, 2)],
            "score": round(self.score, 4),
            "landmarks": [[round(float(x), 1), round(float(y), 1)] for x, y in self.landmarks],
        }


@dataclass(frozen=True)
class FaceQuality:
    passed: bool
    reason: str
    min_side_px: float
    det_score: float
    sharpness: float


def preprocess_scrfd(
    image_bgr: np.ndarray, input_size: int = 640
) -> tuple[np.ndarray, float]:
    """Aspect-preserving top-left resize + zero padding for InsightFace SCRFD."""
    orig_h, orig_w = image_bgr.shape[:2]
    im_ratio = orig_h / float(orig_w)
    if im_ratio > 1.0:
        new_h = input_size
        new_w = max(1, int(round(new_h / im_ratio)))
    else:
        new_w = input_size
        new_h = max(1, int(round(new_w * im_ratio)))

    det_scale = new_h / float(orig_h)
    resized = cv2.resize(image_bgr, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
    canvas = np.zeros((input_size, input_size, 3), dtype=np.uint8)
    canvas[:new_h, :new_w, :] = resized

    rgb = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB).astype(np.float32)
    norm = (rgb - 127.5) / 128.0
    tensor = np.ascontiguousarray(np.transpose(norm, (2, 0, 1))[None, ...], dtype=np.float32)
    return tensor, det_scale


def _nms_xyxy(boxes: np.ndarray, scores: np.ndarray, iou_threshold: float) -> list[int]:
    if len(boxes) == 0:
        return []
    x1, y1, x2, y2 = boxes[:, 0], boxes[:, 1], boxes[:, 2], boxes[:, 3]
    areas = np.maximum(0.0, x2 - x1 + 1.0) * np.maximum(0.0, y2 - y1 + 1.0)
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
        w = np.maximum(0.0, xx2 - xx1 + 1.0)
        h = np.maximum(0.0, yy2 - yy1 + 1.0)
        inter = w * h
        iou = inter / (areas[i] + areas[order[1:]] - inter + 1e-6)
        order = order[1:][iou <= iou_threshold]
    return keep


def decode_scrfd_outputs(
    outputs: dict[str, np.ndarray],
    det_scale: float,
    orig_shape: tuple[int, int],
    input_size: int = 640,
    score_threshold: float = 0.50,
    nms_threshold: float = 0.40,
    strides: tuple[int, ...] = (8, 16, 32),
    num_anchors: int = 2,
) -> list[FaceDetection]:
    """Decode SCRFD-500MF 9-tensor FPN outputs into FaceDetection instances."""
    orig_h, orig_w = orig_shape
    # Group outputs by (row_count, col_count) so decoding does not rely on brittle layer names
    by_cols: dict[int, list[np.ndarray]] = {1: [], 4: [], 10: []}
    for arr in outputs.values():
        mat = arr[0] if arr.ndim == 3 and arr.shape[0] == 1 else arr
        if mat.ndim == 2 and mat.shape[1] in by_cols:
            by_cols[mat.shape[1]].append(mat)

    if not (len(by_cols[1]) == len(strides) and len(by_cols[4]) == len(strides)):
        raise ValueError(
            f"Unexpected SCRFD outputs: {[ (k, v.shape) for k, v in outputs.items() ]}"
        )

    # Sort each group by descending anchor count -> matches strides (8, 16, 32)
    score_list = sorted(by_cols[1], key=lambda a: a.shape[0], reverse=True)
    bbox_list = sorted(by_cols[4], key=lambda a: a.shape[0], reverse=True)
    kps_list = sorted(by_cols[10], key=lambda a: a.shape[0], reverse=True)

    all_boxes: list[np.ndarray] = []
    all_scores: list[np.ndarray] = []
    all_kps: list[np.ndarray] = []

    for idx, stride in enumerate(strides):
        scores = score_list[idx].reshape(-1)
        pos_inds = np.where(scores >= score_threshold)[0]
        if pos_inds.size == 0:
            continue

        fh = input_size // stride
        fw = input_size // stride
        anchor_centers = np.stack(np.mgrid[:fh, :fw][::-1], axis=-1).astype(np.float32)
        anchor_centers = (anchor_centers * stride).reshape(-1, 2)
        if num_anchors > 1:
            anchor_centers = np.stack([anchor_centers] * num_anchors, axis=1).reshape(-1, 2)

        centers = anchor_centers[pos_inds]
        bpred = bbox_list[idx][pos_inds] * stride
        x1 = centers[:, 0] - bpred[:, 0]
        y1 = centers[:, 1] - bpred[:, 1]
        x2 = centers[:, 0] + bpred[:, 2]
        y2 = centers[:, 1] + bpred[:, 3]
        boxes = np.stack([x1, y1, x2, y2], axis=-1)

        if kps_list:
            kpred = kps_list[idx][pos_inds] * stride
            kps = np.empty((pos_inds.size, 5, 2), dtype=np.float32)
            for p in range(5):
                kps[:, p, 0] = centers[:, 0] + kpred[:, 2 * p]
                kps[:, p, 1] = centers[:, 1] + kpred[:, 2 * p + 1]
        else:
            kps = np.zeros((pos_inds.size, 5, 2), dtype=np.float32)

        all_boxes.append(boxes)
        all_scores.append(scores[pos_inds])
        all_kps.append(kps)

    if not all_boxes:
        return []

    boxes_cat = np.concatenate(all_boxes, axis=0) / det_scale
    scores_cat = np.concatenate(all_scores, axis=0)
    kps_cat = np.concatenate(all_kps, axis=0) / det_scale

    keep = _nms_xyxy(boxes_cat, scores_cat, nms_threshold)
    detections: list[FaceDetection] = []
    for i in keep:
        x1 = max(0.0, min(float(boxes_cat[i, 0]), float(orig_w)))
        y1 = max(0.0, min(float(boxes_cat[i, 1]), float(orig_h)))
        x2 = max(0.0, min(float(boxes_cat[i, 2]), float(orig_w)))
        y2 = max(0.0, min(float(boxes_cat[i, 3]), float(orig_h)))
        if x2 <= x1 or y2 <= y1:
            continue
        detections.append(
            FaceDetection(
                x1=x1,
                y1=y1,
                x2=x2,
                y2=y2,
                score=float(scores_cat[i]),
                landmarks=kps_cat[i].astype(np.float32),
            )
        )
    detections.sort(key=lambda d: d.score, reverse=True)
    return detections


def align_face_112(image_bgr: np.ndarray, landmarks_5: np.ndarray) -> np.ndarray:
    """Align a face to canonical 112x112 ArcFace coordinates using 5-point similarity transform."""
    src = np.asarray(landmarks_5, dtype=np.float32).reshape(5, 2)
    matrix, _ = cv2.estimateAffinePartial2D(src, ARCFACE_REF_LANDMARKS, method=cv2.LMEDS)
    if matrix is None:
        # Fallback to bounding-box resize if landmarks are degenerate
        x1, y1 = np.maximum(0, np.floor(src.min(axis=0)).astype(int))
        x2, y2 = np.ceil(src.max(axis=0)).astype(int)
        crop = image_bgr[max(0, y1) : max(y1 + 1, y2), max(0, x1) : max(x1 + 1, x2)]
        return cv2.resize(crop, (112, 112), interpolation=cv2.INTER_LINEAR)
    return cv2.warpAffine(
        image_bgr,
        matrix,
        (112, 112),
        flags=cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(0, 0, 0),
    )


def evaluate_face_quality(
    face: FaceDetection,
    aligned_112: np.ndarray,
    min_face_size: float = 32.0,
    min_det_score: float = 0.50,
    min_sharpness: float = 20.0,
) -> FaceQuality:
    """Reject tiny, low-confidence, or severely blurred faces before identity matching."""
    min_side = min(face.width, face.height)
    gray = cv2.cvtColor(aligned_112, cv2.COLOR_BGR2GRAY)
    sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())

    if face.score < min_det_score:
        return FaceQuality(False, f"low_det_score({face.score:.2f})", min_side, face.score, sharpness)
    if min_side < min_face_size:
        return FaceQuality(False, f"face_too_small({min_side:.1f}px)", min_side, face.score, sharpness)
    if sharpness < min_sharpness:
        return FaceQuality(False, f"blurry({sharpness:.1f})", min_side, face.score, sharpness)
    return FaceQuality(True, "ok", min_side, face.score, sharpness)


class ScrfdFaceDetector:
    """OVMS client for InsightFace SCRFD-500MF face + 5-landmark detection."""

    def __init__(
        self,
        ovms: OvmsBinaryClient,
        model_name: str = "scrfd_500m",
        input_size: int = 640,
        score_threshold: float = 0.50,
        nms_threshold: float = 0.40,
    ) -> None:
        self.ovms = ovms
        self.model_name = model_name
        self.input_size = input_size
        self.score_threshold = score_threshold
        self.nms_threshold = nms_threshold

    def detect(self, image_bgr: np.ndarray) -> list[FaceDetection]:
        tensor, det_scale = preprocess_scrfd(image_bgr, self.input_size)
        outputs = self.ovms.infer(self.model_name, tensor)
        return decode_scrfd_outputs(
            outputs,
            det_scale=det_scale,
            orig_shape=image_bgr.shape[:2],
            input_size=self.input_size,
            score_threshold=self.score_threshold,
            nms_threshold=self.nms_threshold,
        )


class ArcFaceEmbedder:
    """OVMS client for InsightFace MobileFaceNet WebFace600K (512-D L2-normalized embedding)."""

    def __init__(
        self,
        ovms: OvmsBinaryClient,
        model_name: str = "arcface_mbf",
    ) -> None:
        self.ovms = ovms
        self.model_name = model_name

    def embed_aligned(self, aligned_112_bgr: np.ndarray) -> np.ndarray:
        if aligned_112_bgr.shape[:2] != (112, 112):
            aligned_112_bgr = cv2.resize(
                aligned_112_bgr, (112, 112), interpolation=cv2.INTER_LINEAR
            )
        rgb = cv2.cvtColor(aligned_112_bgr, cv2.COLOR_BGR2RGB).astype(np.float32)
        norm = (rgb - 127.5) / 127.5
        tensor = np.ascontiguousarray(
            np.transpose(norm, (2, 0, 1))[None, ...], dtype=np.float32
        )
        outputs = self.ovms.infer(self.model_name, tensor)
        raw = next(iter(outputs.values()))
        return l2_normalize(raw)
