import numpy as np

from src.asmr_matching import programme_windows
from src.asmr_segments import merge_programmes


def test_feature_library_and_negative_filter():
    features = np.zeros((4, 8))
    positive = {'vector': [0] * 8, 'label': 'A', 'review': 'correct'}
    negative = {'vector': [0] * 8, 'label': 'A', 'review': 'false_positive'}
    assert programme_windows(features, [], 2) == []
    assert programme_windows(features, [negative], 2) == []
    assert programme_windows(features, [positive, negative], 2) == []
    assert len(programme_windows(features, [positive], 0)) == 2
    assert programme_windows(np.ones((2, 8)), [positive], .01) == []


def test_merge_interruption_and_threshold_boundary():
    def w(start, end, label):
        return {'start': start, 'end': end, 'label': label, 'distance': 1}
    result = merge_programmes([w(0, 10, 'A'), w(10, 190, 'B'), w(190, 200, 'A'),
                               w(200, 381, 'C'), w(381, 400, 'A')], 180)
    assert [(r['start'], r['end'], r['label']) for r in result] == [(0, 200, 'A'), (200, 381, 'C'), (381, 400, 'A')]
    assert [r['label'] for r in result[0]['parts']] == ['A', 'B', 'A']
