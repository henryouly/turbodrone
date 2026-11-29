"""End-to-end Known People Recognition pipeline backed by OpenVINO Model Server."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Sequence

import cv2
import numpy as np

from face_models import (
    ArcFaceEmbedder,
    FaceDetection,
    FaceQuality,
    ScrfdFaceDetector,
    align_face_112,
    evaluate_face_quality,
)
from gallery import GalleryMatch, KnownPeopleGallery, UNKNOWN_IDENTITY
from ovms_client import OvmsBinaryClient
from person_models import PersonBox, PersonReidEmbedder, Yolo26PersonDetector
from tracker import FrameObservation, SessionIdentityTracker


@dataclass(frozen=True)
class RecognizedPerson:
    track_id: int
    person_box: PersonBox
    face: FaceDetection | None
    face_quality: FaceQuality | None
    face_match: GalleryMatch | None
    identity: str
    is_known: bool
    confidence: float
    match_source: str

    def to_dict(self) -> dict:
        return {
            "track_id": self.track_id,
            "identity": self.identity,
            "status": "known" if self.is_known else "unknown",
            "confidence": round(self.confidence, 4),
            "match_source": self.match_source,
            "person_bbox": self.person_box.to_list(),
            "person_score": round(self.person_box.confidence, 4),
            "face": self.face.to_dict() if self.face is not None else None,
            "face_quality": (
                {
                    "passed": self.face_quality.passed,
                    "reason": self.face_quality.reason,
                    "min_side_px": round(self.face_quality.min_side_px, 1),
                    "sharpness": round(self.face_quality.sharpness, 1),
                }
                if self.face_quality is not None
                else None
            ),
            "face_match": self.face_match.to_dict() if self.face_match is not None else None,
        }


@dataclass(frozen=True)
class PipelineTimings:
    yolo_ms: float
    scrfd_ms: float
    arcface_ms: float
    reid_ms: float
    total_ms: float

    def to_dict(self) -> dict:
        return {
            "yolo_ms": round(self.yolo_ms, 2),
            "scrfd_ms": round(self.scrfd_ms, 2),
            "arcface_ms": round(self.arcface_ms, 2),
            "reid_ms": round(self.reid_ms, 2),
            "total_ms": round(self.total_ms, 2),
        }


def associate_faces_to_persons(
    persons: Sequence[PersonBox],
    faces: Sequence[FaceDetection],
) -> tuple[dict[int, FaceDetection], list[FaceDetection]]:
    """Assign each detected face to at most one person box (preferring upper-body containment).

    Returns:
        (person_index -> FaceDetection, unmatched_faces)
    """
    candidates: list[tuple[float, int, int]] = []
    for p_idx, p in enumerate(persons):
        for f_idx, f in enumerate(faces):
            fx, fy = f.center
            if not (p.x1 <= fx <= p.x2 and p.y1 <= fy <= p.y2):
                continue
            # Prefer faces located in the upper 60% of the person bounding box
            rel_y = (fy - p.y1) / max(1.0, p.height)
            upper_bonus = 1.0 if rel_y <= 0.60 else 0.4
            score = upper_bonus * f.score * (f.width * f.height)
            candidates.append((score, p_idx, f_idx))

    candidates.sort(key=lambda item: item[0], reverse=True)
    assigned_faces: dict[int, FaceDetection] = {}
    used_face_indices: set[int] = set()
    for _, p_idx, f_idx in candidates:
        if p_idx in assigned_faces or f_idx in used_face_indices:
            continue
        assigned_faces[p_idx] = faces[f_idx]
        used_face_indices.add(f_idx)

    unmatched = [faces[i] for i in range(len(faces)) if i not in used_face_indices]
    return assigned_faces, unmatched


def draw_recognitions(
    image_bgr: np.ndarray,
    results: Sequence[RecognizedPerson],
    draw_landmarks: bool = True,
) -> np.ndarray:
    """Draw person boxes (green=known, red=unknown), face boxes, and 5-point landmarks."""
    canvas = image_bgr.copy()
    for r in results:
        p1 = (int(round(r.person_box.x1)), int(round(r.person_box.y1)))
        p2 = (int(round(r.person_box.x2)), int(round(r.person_box.y2)))
        color = (0, 210, 0) if r.is_known else (0, 60, 235)
        cv2.rectangle(canvas, p1, p2, color, 2)

        if r.is_known:
            label = f"{r.identity} {r.confidence:.2f} [{r.match_source}]"
        else:
            cand_hint = (
                f" ({r.face_match.best_score:.2f})"
                if r.face_match is not None and r.face_match.best_candidate is not None
                else ""
            )
            label = f"UNKNOWN #{r.track_id}{cand_hint}"

        (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.55, 1)
        ly = max(p1[1] - 6, th + 6)
        cv2.rectangle(canvas, (p1[0], ly - th - 4), (p1[0] + tw + 6, ly + 2), color, cv2.FILLED)
        cv2.putText(
            canvas,
            label,
            (p1[0] + 3, ly - 2),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.55,
            (255, 255, 255),
            1,
            cv2.LINE_AA,
        )

        if r.face is not None:
            fp1 = (int(round(r.face.x1)), int(round(r.face.y1)))
            fp2 = (int(round(r.face.x2)), int(round(r.face.y2)))
            cv2.rectangle(canvas, fp1, fp2, (255, 220, 0), 1)
            if draw_landmarks:
                for lx, ly_pt in r.face.landmarks:
                    cv2.circle(canvas, (int(round(lx)), int(round(ly_pt))), 2, (0, 255, 255), -1)

    return canvas


class KnownPeopleRecognizer:
    """Orchestrates OVMS YOLO26n + SCRFD + ArcFace + OSNet Re-ID + Gallery + Tracker."""

    def __init__(
        self,
        ovms: OvmsBinaryClient,
        gallery: KnownPeopleGallery,
        tracker: SessionIdentityTracker | None = None,
        enable_body_reid: bool = True,
        min_face_size: float = 32.0,
        min_face_score: float = 0.50,
        min_sharpness: float = 15.0,
        person_conf: float = 0.30,
    ) -> None:
        self.ovms = ovms
        self.gallery = gallery
        self.tracker = tracker or SessionIdentityTracker(confirm_votes=1)
        self.enable_body_reid = enable_body_reid
        self.min_face_size = min_face_size
        self.min_face_score = min_face_score
        self.min_sharpness = min_sharpness

        self.person_detector = Yolo26PersonDetector(ovms, conf_threshold=person_conf)
        self.face_detector = ScrfdFaceDetector(ovms, score_threshold=min_face_score)
        self.face_embedder = ArcFaceEmbedder(ovms)
        self.body_embedder = PersonReidEmbedder(ovms)

    def check_health(self) -> dict:
        models = ("yolo26n", "scrfd_500m", "arcface_mbf", "person_reid")
        status: dict[str, dict] = {}
        for name in models:
            ready = self.ovms.is_model_ready(name)
            meta = self.ovms.get_model_metadata(name) if ready else None
            status[name] = {
                "ready": ready,
                "inputs": meta.get("inputs") if meta else None,
                "outputs": meta.get("outputs") if meta else None,
            }
        return {"server_ready": self.ovms.is_ready(), "models": status}

    def extract_enrollment_embedding(
        self,
        image_bgr: np.ndarray,
        min_sharpness: float = 25.0,
    ) -> tuple[np.ndarray, FaceDetection, FaceQuality]:
        """Detect the most prominent face in an enrollment image and return its 512-D embedding."""
        faces = self.face_detector.detect(image_bgr)
        if not faces:
            raise ValueError("No face detected in enrollment image")

        # Pick largest face (area * score)
        best_face = max(faces, key=lambda f: f.width * f.height * f.score)
        aligned = align_face_112(image_bgr, best_face.landmarks)
        quality = evaluate_face_quality(
            best_face,
            aligned,
            min_face_size=self.min_face_size,
            min_det_score=self.min_face_score,
            min_sharpness=min_sharpness,
        )
        if not quality.passed:
            raise ValueError(f"Enrollment face rejected by quality gate: {quality.reason}")

        emb = self.face_embedder.embed_aligned(aligned)
        return emb, best_face, quality

    def recognize_frame(
        self,
        image_bgr: np.ndarray,
        timestamp: float | None = None,
        stateless: bool = False,
    ) -> tuple[list[RecognizedPerson], PipelineTimings]:
        """Run full detection + face/body recognition on a single BGR frame."""
        t_start = time.perf_counter()
        now = time.monotonic() if timestamp is None else timestamp

        # Stage 1: Person detection (YOLO26n)
        t0 = time.perf_counter()
        persons = self.person_detector.detect(image_bgr)
        yolo_ms = (time.perf_counter() - t0) * 1000.0

        # Stage 2: Face detection + 5-point landmarks (SCRFD-500MF)
        t1 = time.perf_counter()
        faces = self.face_detector.detect(image_bgr)
        scrfd_ms = (time.perf_counter() - t1) * 1000.0

        assigned_faces, unmatched_faces = associate_faces_to_persons(persons, faces)

        # If a close-up portrait face wasn't enclosed by a YOLO person box, synthesize a box for it
        all_persons = list(persons)
        for face in unmatched_faces:
            idx = len(all_persons)
            all_persons.append(PersonBox(face.x1, face.y1, face.x2, face.y2, face.score))
            assigned_faces[idx] = face

        # Stage 3 & 4: ArcFace embeddings + optional Body Re-ID embeddings
        arcface_ms = 0.0
        reid_ms = 0.0
        observations: list[FrameObservation] = []
        face_qualities: list[FaceQuality | None] = []
        face_matches: list[GalleryMatch | None] = []
        linked_faces: list[FaceDetection | None] = []

        for idx, pbox in enumerate(all_persons):
            face = assigned_faces.get(idx)
            linked_faces.append(face)

            f_qual: FaceQuality | None = None
            f_match: GalleryMatch | None = None
            if face is not None:
                aligned = align_face_112(image_bgr, face.landmarks)
                f_qual = evaluate_face_quality(
                    face,
                    aligned,
                    min_face_size=self.min_face_size,
                    min_det_score=self.min_face_score,
                    min_sharpness=self.min_sharpness,
                )
                if f_qual.passed:
                    ta = time.perf_counter()
                    emb = self.face_embedder.embed_aligned(aligned)
                    arcface_ms += (time.perf_counter() - ta) * 1000.0
                    f_match = self.gallery.match(emb)

            body_emb: np.ndarray | None = None
            if self.enable_body_reid:
                tr = time.perf_counter()
                body_emb = self.body_embedder.embed_box(image_bgr, pbox)
                reid_ms += (time.perf_counter() - tr) * 1000.0

            face_qualities.append(f_qual)
            face_matches.append(f_match)
            observations.append(
                FrameObservation(box=pbox, face_match=f_match, body_embedding=body_emb)
            )

        if stateless:
            results = []
            for idx, obs in enumerate(observations):
                fm = obs.face_match
                is_known = bool(fm and fm.is_known)
                results.append(
                    RecognizedPerson(
                        track_id=idx + 1,
                        person_box=obs.box,
                        face=linked_faces[idx],
                        face_quality=face_qualities[idx],
                        face_match=fm,
                        identity=fm.identity if is_known and fm else UNKNOWN_IDENTITY,
                        is_known=is_known,
                        confidence=fm.score if fm else 0.0,
                        match_source="face" if is_known else "none",
                    )
                )
        else:
            decisions = self.tracker.update(observations, timestamp=now)
            results = [
                RecognizedPerson(
                    track_id=dec.track_id,
                    person_box=all_persons[idx],
                    face=linked_faces[idx],
                    face_quality=face_qualities[idx],
                    face_match=face_matches[idx],
                    identity=dec.identity,
                    is_known=dec.is_known,
                    confidence=dec.confidence,
                    match_source=dec.match_source,
                )
                for idx, dec in enumerate(decisions)
            ]

        total_ms = (time.perf_counter() - t_start) * 1000.0
        return results, PipelineTimings(
            yolo_ms=yolo_ms,
            scrfd_ms=scrfd_ms,
            arcface_ms=arcface_ms,
            reid_ms=reid_ms,
            total_ms=total_ms,
        )
