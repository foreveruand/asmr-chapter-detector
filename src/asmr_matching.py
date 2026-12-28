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


def programme_windows(features, references, threshold, window_seconds=2, progress=None):
    """Match consecutive mean feature windows to labelled, cross-recording samples."""
    if not references:
        return []
    vectors = np.asarray([r['vector'] for r in references], dtype=float) / SCALE
    context_penalty = np.array([0.5 if r.get('context') else 0.0 for r in references])
    positive = np.array([r['review'] in ('correct', 'missed') and bool(r['label']) for r in references])
    negatives = {}
    for i, reference in enumerate(references):
        if reference['review'] == 'false_positive' and reference['label']:
            negatives.setdefault(reference['label'], []).append(i)
    if not positive.any():
        return []
    result = []
    for start in range(0, len(features), window_seconds):
        if progress and start % 120 == 0:
            progress()
        window = features[start:start + window_seconds]
        if not len(window):
            continue
        query = np.mean(window, axis=0) / SCALE
        distances = np.linalg.norm(vectors - query, axis=1) + context_penalty
        index = int(np.argmin(np.where(positive, distances, np.inf)))
        distance = float(distances[index])
        label = references[index]['label']
        indices = negatives.get(label, [])
        negative = float(np.min(distances[indices])) if indices else None
        if math.isfinite(distance) and distance <= threshold and (negative is None or negative > distance):
            result.append({'start': start, 'end': start + len(window), 'label': label, 'distance': distance,
                           'negative_distance': negative})
    return result
