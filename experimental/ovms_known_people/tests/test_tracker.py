"""Unit tests for hybrid Face + Body Re-ID SessionIdentityTracker."""

from __future__ import annotations

import numpy as np

from gallery import GalleryMatch, UNKNOWN_IDENTITY
from person_models import PersonBox
from tracker import FrameObservation, SessionIdentityTracker


def _body_vec(index: int) -> np.ndarray:
    v = np.zeros(256, dtype=np.float32)
    v[index] = 1.0
    return v


def _known_face(name: str, score: float = 0.75) -> GalleryMatch:
    return GalleryMatch(
        identity=name,
        is_known=True,
        score=score,
        best_candidate=name,
        best_score=score,
        second_score=0.1,
        margin=score - 0.1,
        reason="matched",
    )


def _unknown_face(score: float = 0.15) -> GalleryMatch:
    return GalleryMatch(
        identity=UNKNOWN_IDENTITY,
        is_known=False,
        score=score,
        best_candidate="Alice",
        best_score=score,
        second_score=0.05,
        margin=0.1,
        reason="below_threshold",
    )


def test_face_confirmation_and_turnaround_persistence() -> None:
    tracker = SessionIdentityTracker(confirm_votes=2, session_body_ttl_s=60.0)
    box = PersonBox(100, 100, 260, 460, 0.95)
    alice_body = _body_vec(0)

    # Frame 1: 1st face vote -> tentative (not yet confirmed)
    d1 = tracker.update([FrameObservation(box, _known_face("Alice", 0.72), alice_body)], timestamp=1.0)
    assert len(d1) == 1
    assert not d1[0].is_known
    assert d1[0].match_source == "face_tentative"

    # Frame 2: 2nd consistent face vote -> confirmed + binds session body embedding
    d2 = tracker.update([FrameObservation(box, _known_face("Alice", 0.78), alice_body)], timestamp=1.1)
    assert d2[0].is_known
    assert d2[0].identity == "Alice"
    assert d2[0].match_source == "face"
    assert d2[0].track_id == d1[0].track_id

    # Frame 3: Alice turns around (face=None) -> retains identity via track_memory
    box_moved = PersonBox(115, 100, 275, 460, 0.93)
    d3 = tracker.update([FrameObservation(box_moved, None, alice_body)], timestamp=1.2)
    assert d3[0].is_known
    assert d3[0].identity == "Alice"
    assert d3[0].match_source == "track_memory"

    # Frame 4: After track TTL expires (>2s), Alice re-enters across the room with back turned
    # -> recovered via ephemeral session body_reid!
    far_box = PersonBox(500, 100, 660, 460, 0.91)
    d4 = tracker.update([FrameObservation(far_box, None, alice_body)], timestamp=5.0)
    assert d4[0].is_known
    assert d4[0].identity == "Alice"
    assert d4[0].match_source == "body_reid"

    # Stranger with different body embedding stays unknown
    stranger_box = PersonBox(50, 100, 180, 420, 0.90)
    d5 = tracker.update(
        [FrameObservation(stranger_box, _unknown_face(), _body_vec(10))], timestamp=5.1
    )
    assert not d5[0].is_known
    assert d5[0].identity == UNKNOWN_IDENTITY

    # After session_body_ttl_s expires, body_reid no longer matches without a fresh face hit
    d6 = tracker.update([FrameObservation(far_box, None, alice_body)], timestamp=100.0)
    assert not d6[0].is_known
    assert d6[0].identity == UNKNOWN_IDENTITY
