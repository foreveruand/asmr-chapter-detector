"""Experimental interval post-processing; never assigns a programme label."""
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
