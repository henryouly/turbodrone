"""Hybrid Face + Body Re-ID session tracker for identity continuity across frames.

Design invariants:
- Face recognition (Tier 1) is the sole authority for establishing a `known` identity.
- Once a track accumulates `confirm_votes` consistent face matches for a known person,
  an ephemeral session body Re-ID embedding is bound to that person (RAM only, TTL-bound).
- When a known person turns away from the camera or briefly exits and re-enters within
  the same session, track memory and session body Re-ID maintain their `known` label.
- Unrecognized people remain `unknown` and never receive a known identity unless a
  high-similarity session body binding matches an already face-confirmed person.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from gallery import GalleryMatch, UNKNOWN_IDENTITY
from person_models import PersonBox, l2_normalize


def box_iou(a: PersonBox, b: PersonBox) -> float:
    xx1 = max(a.x1, b.x1)
    yy1 = max(a.y1, b.y1)
    xx2 = min(a.x2, b.x2)
    yy2 = min(a.y2, b.y2)
    inter = max(0.0, xx2 - xx1) * max(0.0, yy2 - yy1)
    if inter <= 0.0:
        return 0.0
    union = a.area + b.area - inter
    return inter / (union + 1e-6)


@dataclass
class FrameObservation:
    """Single person detection in a frame with optional face match & body Re-ID vector."""

    box: PersonBox
    face_match: GalleryMatch | None = None
    body_embedding: np.ndarray | None = None


@dataclass
class TrackDecision:
    track_id: int
    identity: str
    is_known: bool
    confidence: float
    match_source: str  # "face", "track_memory", "body_reid", "none"


@dataclass
class _ActiveTrack:
    track_id: int
    box: PersonBox
    last_seen: float
    identity: str = UNKNOWN_IDENTITY
    is_known: bool = False
    confidence: float = 0.0
    body_embedding: np.ndarray | None = None
    vote_candidate: str | None = None
    vote_count: int = 0
    conflict_candidate: str | None = None
    conflict_count: int = 0


@dataclass
class _SessionBodyBinding:
    identity: str
    embedding: np.ndarray
    updated_at: float
    samples: int = 1


@dataclass
class SessionIdentityTracker:
    """Associates detections across frames and fuses face recognition with session body Re-ID."""

    confirm_votes: int = 2
    iou_threshold: float = 0.30
    body_reid_threshold: float = 0.72
    body_reid_margin: float = 0.06
    track_ttl_s: float = 2.0
    session_body_ttl_s: float = 600.0
    ema_alpha: float = 0.25

    _next_track_id: int = 1
    _tracks: dict[int, _ActiveTrack] = field(default_factory=dict)
    _session_bodies: dict[str, _SessionBodyBinding] = field(default_factory=dict)

    def reset(self) -> None:
        self._tracks.clear()
        self._session_bodies.clear()
        self._next_track_id = 1

    def _expire_stale(self, now: float) -> None:
        stale_tracks = [
            tid for tid, tr in self._tracks.items() if (now - tr.last_seen) > self.track_ttl_s
        ]
        for tid in stale_tracks:
            del self._tracks[tid]

        stale_bodies = [
            name
            for name, binding in self._session_bodies.items()
            if (now - binding.updated_at) > self.session_body_ttl_s
        ]
        for name in stale_bodies:
            del self._session_bodies[name]

    def _update_session_body(self, identity: str, body_emb: np.ndarray | None, now: float) -> None:
        if body_emb is None:
            return
        vec = l2_normalize(body_emb)
        existing = self._session_bodies.get(identity)
        if existing is None:
            self._session_bodies[identity] = _SessionBodyBinding(
                identity=identity, embedding=vec, updated_at=now, samples=1
            )
        else:
            blended = l2_normalize((1.0 - self.ema_alpha) * existing.embedding + self.ema_alpha * vec)
            existing.embedding = blended
            existing.updated_at = now
            existing.samples += 1

    def _match_session_body(self, body_emb: np.ndarray | None) -> tuple[str | None, float]:
        if body_emb is None or not self._session_bodies:
            return None, 0.0
        q = l2_normalize(body_emb)
        scored = [
            (name, float(np.dot(binding.embedding, q)))
            for name, binding in self._session_bodies.items()
        ]
        scored.sort(key=lambda item: item[1], reverse=True)
        best_name, best_sim = scored[0]
        if best_sim < self.body_reid_threshold:
            return None, best_sim
        if len(scored) > 1 and (best_sim - scored[1][1]) < self.body_reid_margin:
            return None, best_sim
        return best_name, best_sim

    def _associate_tracks(self, observations: list[FrameObservation]) -> dict[int, int]:
        """Greedy association of observation index -> existing track_id using IoU + body Re-ID."""
        if not self._tracks or not observations:
            return {}

        pairs: list[tuple[float, int, int]] = []
        for obs_idx, obs in enumerate(observations):
            for tid, tr in self._tracks.items():
                iou = box_iou(obs.box, tr.box)
                reid_sim = 0.0
                if obs.body_embedding is not None and tr.body_embedding is not None:
                    reid_sim = float(np.dot(l2_normalize(obs.body_embedding), tr.body_embedding))

                if iou >= self.iou_threshold:
                    score = 0.7 * iou + 0.3 * max(0.0, reid_sim)
                    pairs.append((score, obs_idx, tid))
                elif reid_sim >= self.body_reid_threshold:
                    pairs.append((0.5 * reid_sim, obs_idx, tid))

        pairs.sort(key=lambda item: item[0], reverse=True)
        assigned: dict[int, int] = {}
        used_tracks: set[int] = set()
        for _, obs_idx, tid in pairs:
            if obs_idx in assigned or tid in used_tracks:
                continue
            assigned[obs_idx] = tid
            used_tracks.add(tid)
        return assigned

    def update(
        self,
        observations: list[FrameObservation],
        timestamp: float,
    ) -> list[TrackDecision]:
        """Update tracks with current frame observations and return per-observation decisions."""
        self._expire_stale(timestamp)
        assignments = self._associate_tracks(observations)
        decisions: list[TrackDecision] = []

        for idx, obs in enumerate(observations):
            tid = assignments.get(idx)
            if tid is None:
                tid = self._next_track_id
                self._next_track_id += 1
                tr = _ActiveTrack(track_id=tid, box=obs.box, last_seen=timestamp)
                self._tracks[tid] = tr
            else:
                tr = self._tracks[tid]
                tr.box = obs.box
                tr.last_seen = timestamp

            if obs.body_embedding is not None:
                norm_body = l2_normalize(obs.body_embedding)
                if tr.body_embedding is None:
                    tr.body_embedding = norm_body
                else:
                    tr.body_embedding = l2_normalize(
                        (1.0 - self.ema_alpha) * tr.body_embedding + self.ema_alpha * norm_body
                    )

            match_source = "none"
            decision_conf = 0.0

            # Tier 1: Face recognition result
            if obs.face_match is not None and obs.face_match.is_known:
                candidate = obs.face_match.identity
                if tr.is_known and tr.identity == candidate:
                    tr.confidence = max(tr.confidence, obs.face_match.score)
                    tr.conflict_candidate = None
                    tr.conflict_count = 0
                    self._update_session_body(candidate, tr.body_embedding, timestamp)
                    match_source = "face"
                    decision_conf = obs.face_match.score
                elif tr.is_known and tr.identity != candidate:
                    # Require 2 consecutive conflicting face hits before reassigning a confirmed track
                    if tr.conflict_candidate == candidate:
                        tr.conflict_count += 1
                    else:
                        tr.conflict_candidate = candidate
                        tr.conflict_count = 1
                    if tr.conflict_count >= max(2, self.confirm_votes):
                        tr.identity = candidate
                        tr.is_known = True
                        tr.confidence = obs.face_match.score
                        tr.conflict_candidate = None
                        tr.conflict_count = 0
                        self._update_session_body(candidate, tr.body_embedding, timestamp)
                        match_source = "face"
                        decision_conf = obs.face_match.score
                    else:
                        match_source = "track_memory"
                        decision_conf = tr.confidence
                else:
                    # Unconfirmed track accumulating face votes
                    if tr.vote_candidate == candidate:
                        tr.vote_count += 1
                    else:
                        tr.vote_candidate = candidate
                        tr.vote_count = 1

                    if tr.vote_count >= self.confirm_votes:
                        tr.identity = candidate
                        tr.is_known = True
                        tr.confidence = obs.face_match.score
                        self._update_session_body(candidate, tr.body_embedding, timestamp)
                        match_source = "face"
                        decision_conf = obs.face_match.score
                    else:
                        match_source = "face_tentative"
                        decision_conf = obs.face_match.score
            else:
                # No confirmed face match on this frame
                if tr.is_known:
                    # Retain confirmed identity while person is turned away / occluded
                    match_source = "track_memory"
                    decision_conf = tr.confidence
                    # Refresh session body binding only when no contradicting face was seen
                    if obs.face_match is None:
                        self._update_session_body(tr.identity, tr.body_embedding, timestamp)
                else:
                    # Tier 2 fallback: check if body matches a face-confirmed person from this session
                    # Only use body Re-ID when no clear unknown face contradicts it
                    if obs.face_match is None:
                        reid_name, reid_sim = self._match_session_body(obs.body_embedding)
                        if reid_name is not None:
                            tr.identity = reid_name
                            tr.is_known = True
                            tr.confidence = reid_sim
                            match_source = "body_reid"
                            decision_conf = reid_sim
                    else:
                        decision_conf = obs.face_match.best_score

            decisions.append(
                TrackDecision(
                    track_id=tr.track_id,
                    identity=tr.identity,
                    is_known=tr.is_known,
                    confidence=decision_conf,
                    match_source=match_source,
                )
            )

        return decisions
