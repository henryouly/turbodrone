"""Local on-device embedding gallery for open-set Known People Recognition.

Stores only L2-normalized 512-D ArcFace templates and metadata in a local JSON file
(no raw photos required at runtime).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from person_models import l2_normalize

UNKNOWN_IDENTITY = "unknown"


@dataclass(frozen=True)
class GalleryMatch:
    identity: str
    is_known: bool
    score: float
    best_candidate: str | None
    best_score: float
    second_score: float
    margin: float
    reason: str

    def to_dict(self) -> dict:
        return {
            "identity": self.identity,
            "is_known": self.is_known,
            "score": round(self.score, 4),
            "best_candidate": self.best_candidate,
            "best_score": round(self.best_score, 4),
            "second_score": round(self.second_score, 4),
            "margin": round(self.margin, 4),
            "reason": self.reason,
        }


@dataclass
class EnrolledPerson:
    name: str
    templates: list[np.ndarray]
    sources: list[str]
    updated_at: str

    @property
    def centroid(self) -> np.ndarray:
        stacked = np.stack(self.templates, axis=0)
        return l2_normalize(np.mean(stacked, axis=0))


class KnownPeopleGallery:
    """Multi-template cosine gallery with open-set threshold + ambiguity margin."""

    def __init__(
        self,
        path: Path | str | None = None,
        match_threshold: float = 0.40,
        min_margin: float = 0.05,
        max_weight: float = 0.70,
    ) -> None:
        self.path = Path(path) if path is not None else None
        self.match_threshold = match_threshold
        self.min_margin = min_margin
        self.max_weight = max_weight
        self._people: dict[str, EnrolledPerson] = {}
        if self.path is not None and self.path.exists():
            self.load(self.path)

    def __len__(self) -> int:
        return len(self._people)

    def names(self) -> list[str]:
        return sorted(self._people.keys())

    def summary(self) -> list[dict]:
        return [
            {
                "name": p.name,
                "templates": len(p.templates),
                "sources": list(p.sources),
                "updated_at": p.updated_at,
            }
            for p in (self._people[k] for k in self.names())
        ]

    def enroll(
        self,
        name: str,
        embedding: np.ndarray,
        source: str = "",
        replace: bool = False,
    ) -> int:
        """Add an L2-normalized face embedding for `name`. Returns total templates for `name`."""
        clean_name = name.strip()
        if not clean_name or clean_name.lower() == UNKNOWN_IDENTITY:
            raise ValueError(f"Invalid identity name: {name!r}")

        vec = l2_normalize(embedding)
        now = datetime.now(timezone.utc).isoformat()
        if replace or clean_name not in self._people:
            self._people[clean_name] = EnrolledPerson(
                name=clean_name,
                templates=[vec],
                sources=[source] if source else [],
                updated_at=now,
            )
        else:
            person = self._people[clean_name]
            person.templates.append(vec)
            if source:
                person.sources.append(source)
            person.updated_at = now
        return len(self._people[clean_name].templates)

    def remove(self, name: str) -> bool:
        return self._people.pop(name.strip(), None) is not None

    def score_all(self, query_embedding: np.ndarray) -> list[tuple[str, float]]:
        """Return [(name, blended_cosine_score)] sorted descending."""
        if not self._people:
            return []
        q = l2_normalize(query_embedding)
        scores: list[tuple[str, float]] = []
        centroid_weight = 1.0 - self.max_weight
        for name, person in self._people.items():
            mat = np.stack(person.templates, axis=0)
            template_sims = mat @ q
            max_sim = float(np.max(template_sims))
            centroid_sim = float(np.dot(person.centroid, q))
            blended = self.max_weight * max_sim + centroid_weight * centroid_sim
            scores.append((name, blended))
        scores.sort(key=lambda item: item[1], reverse=True)
        return scores

    def match(
        self,
        query_embedding: np.ndarray,
        threshold: float | None = None,
        min_margin: float | None = None,
    ) -> GalleryMatch:
        """Match a face embedding against enrolled people with open-set rejection."""
        thresh = self.match_threshold if threshold is None else threshold
        margin_req = self.min_margin if min_margin is None else min_margin

        ranked = self.score_all(query_embedding)
        if not ranked:
            return GalleryMatch(
                identity=UNKNOWN_IDENTITY,
                is_known=False,
                score=0.0,
                best_candidate=None,
                best_score=0.0,
                second_score=0.0,
                margin=0.0,
                reason="empty_gallery",
            )

        best_name, best_score = ranked[0]
        second_score = ranked[1][1] if len(ranked) > 1 else -1.0
        margin = best_score - second_score if len(ranked) > 1 else best_score

        if best_score < thresh:
            return GalleryMatch(
                identity=UNKNOWN_IDENTITY,
                is_known=False,
                score=best_score,
                best_candidate=best_name,
                best_score=best_score,
                second_score=max(0.0, second_score) if len(ranked) > 1 else 0.0,
                margin=margin,
                reason=f"below_threshold({best_score:.3f}<{thresh:.3f})",
            )

        if len(ranked) > 1 and margin < margin_req:
            return GalleryMatch(
                identity=UNKNOWN_IDENTITY,
                is_known=False,
                score=best_score,
                best_candidate=best_name,
                best_score=best_score,
                second_score=second_score,
                margin=margin,
                reason=f"ambiguous_margin({margin:.3f}<{margin_req:.3f})",
            )

        return GalleryMatch(
            identity=best_name,
            is_known=True,
            score=best_score,
            best_candidate=best_name,
            best_score=best_score,
            second_score=second_score if len(ranked) > 1 else 0.0,
            margin=margin,
            reason="matched",
        )

    def save(self, path: Path | str | None = None) -> Path:
        target = Path(path) if path is not None else self.path
        if target is None:
            raise ValueError("No gallery path specified")
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "embedding_dim": 512,
            "people": {
                name: {
                    "templates": [vec.tolist() for vec in person.templates],
                    "sources": person.sources,
                    "updated_at": person.updated_at,
                }
                for name, person in sorted(self._people.items())
            },
        }
        target.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return target

    def load(self, path: Path | str) -> None:
        src = Path(path)
        data = json.loads(src.read_text(encoding="utf-8"))
        self._people.clear()
        for name, entry in data.get("people", {}).items():
            templates = [l2_normalize(np.asarray(v, dtype=np.float32)) for v in entry["templates"]]
            if not templates:
                continue
            self._people[name] = EnrolledPerson(
                name=name,
                templates=templates,
                sources=list(entry.get("sources", [])),
                updated_at=entry.get("updated_at", ""),
            )
