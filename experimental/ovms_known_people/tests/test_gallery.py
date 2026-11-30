"""Unit tests for open-set KnownPeopleGallery enrollment, matching, margin, and persistence."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from gallery import KnownPeopleGallery, UNKNOWN_IDENTITY


def _basis(dim: int, index: int) -> np.ndarray:
    vec = np.zeros(dim, dtype=np.float32)
    vec[index] = 1.0
    return vec


def test_gallery_enroll_match_and_unknown_rejection(tmp_path: Path) -> None:
    gallery_path = tmp_path / "known.json"
    g = KnownPeopleGallery(path=gallery_path, match_threshold=0.45, min_margin=0.05)

    alice_v = _basis(512, 0)
    bob_v = _basis(512, 1)
    stranger_v = _basis(512, 2)

    assert g.enroll("Alice", alice_v, source="alice_1.jpg") == 1
    assert g.enroll("Bob", bob_v, source="bob_1.jpg") == 1
    g.save()

    # Reload from disk and verify identical open-set decisions
    g2 = KnownPeopleGallery(path=gallery_path, match_threshold=0.45, min_margin=0.05)
    assert g2.names() == ["Alice", "Bob"]

    # Slightly noisy Alice query -> matches Alice
    q_alice = alice_v * 0.9 + _basis(512, 10) * 0.4
    m_alice = g2.match(q_alice)
    assert m_alice.is_known
    assert m_alice.identity == "Alice"
    assert m_alice.score > 0.85

    # Orthogonal stranger -> rejected as unknown
    m_stranger = g2.match(stranger_v)
    assert not m_stranger.is_known
    assert m_stranger.identity == UNKNOWN_IDENTITY
    assert "below_threshold" in m_stranger.reason

    # Equidistant ambiguous query between Alice and Bob -> rejected by margin check
    q_ambig = alice_v * 0.707 + bob_v * 0.707
    m_ambig = g2.match(q_ambig)
    assert not m_ambig.is_known
    assert m_ambig.identity == UNKNOWN_IDENTITY
    assert "ambiguous_margin" in m_ambig.reason

    assert g2.remove("Bob") is True
    assert g2.names() == ["Alice"]
