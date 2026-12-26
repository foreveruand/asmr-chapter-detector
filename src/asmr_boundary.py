"""Uncalibrated boundary-change matching against manually confirmed examples."""
from __future__ import annotations

import numpy as np

WINDOW = 60
SCALES = np.tile(np.array([10, 5, 10, .4, 1000, .2, .2, .5]), 3)


def signature(features, second):
    values = np.asarray(features, dtype=float)
    if values.ndim != 2 or values.shape[1] != 8 or second < WINDOW or second + WINDOW > len(values):
        return None
    before = np.median(values[second-WINDOW:second], axis=0)
    after = np.median(values[second:second+WINDOW], axis=0)
    if before[0] < -55 or after[0] < -55 or before[7] >= .5 or after[7] >= .5:
        return None
    result = np.concatenate((before, after, after - before))
    return result if np.isfinite(result).all() else None


def rank_candidates(features, examples, limit=5):
    """Rank changes by nearest confirmed example; distance is not confidence."""
    from src.asmr_audio import find_transitions

    vectors = np.asarray(examples, dtype=float)
    if vectors.size == 0:
        return []
    if vectors.ndim != 2 or vectors.shape[1] != 24 or not np.isfinite(vectors).all():
        raise ValueError("invalid boundary examples")
    result = []
    for transition in find_transitions(features):
        vector = signature(features, transition.seconds)
        if vector is None:
            continue
        distance = float(np.min(np.linalg.norm((vectors - vector) / SCALES, axis=1)))
        result.append({"seconds": transition.seconds, "distance": round(distance, 3),
                       "example_count": len(vectors)})
    return sorted(result, key=lambda x: (x["distance"], x["seconds"]))[:limit]
