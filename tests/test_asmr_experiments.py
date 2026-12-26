import json

import numpy as np

from src.asmr_evaluation import evaluate, precision_lower_bound
from src.asmr_matching import compare, sample_vector
from src.asmr_segments import evidence_windows, merge_windows


def test_sample_matching_keeps_labels_and_polarity_separate():
    vector = sample_vector(json.dumps({'version': 2, 'windows': [{'features': [0] * 8}, {'features': [2] * 8}]}))
    assert np.all(vector == 1)
    assert sample_vector('{') is None
    assert sample_vector([float('nan')] * 8) is None
    refs = [{'label': 'tap', 'review': 'correct', 'vector': vector},
            {'label': 'tap', 'review': 'false_positive', 'vector': vector + 1},
            {'label': 'whisper', 'review': 'correct', 'vector': vector + 2}]
    matches = compare(vector, refs)
    assert matches['tap']['positive'] == 0
    assert matches['tap']['negative'] > 0
    assert 'negative' not in matches['whisper']


def test_evaluation_uses_only_other_recordings_and_same_profile():
    def sample(video, profile, review, value, label='tap'):
        return {'video_id': video, 'profile_id': profile, 'review': review, 'label': label, 'features': json.dumps([value] * 8)}
    rows = [sample(1, 1, 'missed', 0), sample(2, 1, 'correct', 0),
            sample(3, 1, 'false_positive', 4), sample(4, 2, 'correct', 0, 'other')]
    result = evaluate(rows, 1)
    assert result['labels']['tap']['tp'] == 2
    assert result['labels']['tap']['tn'] == 1
    assert result['skipped_no_other_recording_positive'] == 1
    assert result['labels']['tap']['recall'] == 1
    assert result['profiles'][1]['tap']['recordings'] == 3
    assert result['profiles'][1]['tap']['precision_lower_95'] < 1
    assert '不能用于自动写入' in result['limitations']


def test_precision_lower_bound_requires_predictions():
    assert precision_lower_bound(0, 0) is None
    assert precision_lower_bound(0, 1) == 0
    assert 0.94 < precision_lower_bound(100, 0) < 1


def test_evidence_smoothing_and_interval_merge():
    windows = evidence_windows([0, 1, 1, 0, 0, 1], threshold=.5, smoothing=2)
    assert windows == [(1, 2), (2, 3), (3, 4), (5, 6)]
    assert merge_windows(windows, max_gap=1, min_duration=3) == [(1, 6)]
    assert merge_windows(windows, max_gap=0, min_duration=3) == [(1, 4)]
