"""Experimental evidence interval processing and matched programme merging."""
import math


def evidence_windows(scores, *, threshold, smoothing=1, window_seconds=1):
    """Convert numeric evidence to intervals after trailing-mean smoothing.

    The caller supplies an experimental score and threshold; neither implies a label.
    """
    if not isinstance(smoothing, int) or smoothing < 1 or not math.isfinite(threshold) or not math.isfinite(window_seconds) or window_seconds <= 0:
        raise ValueError('invalid evidence parameters')
    scores = list(scores)
    if any(not math.isfinite(score) for score in scores):
        raise ValueError('invalid score')
    total = 0.0
    result = []
    for index, score in enumerate(scores):
        total += score
        if index >= smoothing:
            total -= scores[index - smoothing]
        if total / min(index + 1, smoothing) >= threshold:
            result.append((index * window_seconds, (index + 1) * window_seconds))
    return result


def merge_windows(windows, *, max_gap=0, min_duration=1):
    """Merge ordered evidence intervals with a configurable gap and duration."""
    if not math.isfinite(max_gap) or not math.isfinite(min_duration) or max_gap < 0 or min_duration <= 0:
        raise ValueError('invalid interval parameters')
    merged = []
    for start, end in sorted(windows):
        if not math.isfinite(start) or not math.isfinite(end) or start < 0 or end <= start:
            raise ValueError('invalid window')
        if merged and start <= merged[-1][1] + max_gap:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return [(start, end) for start, end in merged if end - start >= min_duration]


def merge_programmes(windows, max_gap=180):
    """Merge matching labels across short interruptions; keep their original runs."""
    if not math.isfinite(max_gap) or max_gap < 0:
        raise ValueError('invalid interval parameters')
    runs = []
    for w in windows:
        w = dict(w)
        if runs and w['label'] == runs[-1]['label'] and w['start'] == runs[-1]['end']:
            runs[-1]['end'] = w['end']
            runs[-1]['distance'] = max(runs[-1]['distance'], w['distance'])
            if w.get('negative_distance') is not None:
                old = runs[-1].get('negative_distance')
                runs[-1]['negative_distance'] = min(old, w['negative_distance']) if old is not None else w['negative_distance']
        else:
            runs.append(w)
    result = []
    while runs:
        current = runs.pop(0)
        parts = [dict(current)]
        while True:
            match = next((i for i, r in enumerate(runs) if r['label'] == current['label']), None)
            if match is None or runs[match]['start'] - current['end'] > max_gap:
                break
            consumed = runs[:match + 1]
            del runs[:match + 1]
            parts.extend(dict(r) for r in consumed)
            current['end'] = consumed[-1]['end']
            current['distance'] = max(current['distance'], consumed[-1]['distance'])
            negative = consumed[-1].get('negative_distance')
            if negative is not None:
                old = current.get('negative_distance')
                current['negative_distance'] = min(old, negative) if old is not None else negative
        current['parts'] = parts
        result.append(current)
    return result
