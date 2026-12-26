"""Experimental, uncalibrated comparison of reviewed acoustic samples."""
import json
import math

import numpy as np

SCALE = np.array([10, 5, 10, .4, 1000, .2, .2, .5])


def sample_vector(raw):
    """Summarize legacy or windowed samples; reject malformed data."""
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
        vectors = [data] if isinstance(data, list) else [w['features'] for w in data['windows']]
        array = np.asarray(vectors, dtype=float)
        if array.ndim != 2 or array.shape[1] != 8 or not len(array) or not np.isfinite(array).all():
            return None
        return np.median(array, axis=0)
    except (ValueError, TypeError, KeyError):
        return None


def compare(query, references):
    """Return nearest positive and negative distances per label, not probabilities."""
    results = {}
    for reference in references:
        label, review, vector = reference['label'], reference['review'], reference['vector']
        if not label or review not in ('correct', 'missed', 'false_positive'):
            continue
        distance = float(np.linalg.norm((query - vector) / SCALE))
        if not math.isfinite(distance):
            continue
        category = 'negative' if review == 'false_positive' else 'positive'
        item = results.setdefault(label, {})
        item[category] = min(distance, item.get(category, math.inf))
    return results
