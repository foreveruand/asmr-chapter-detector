import numpy as np

from src.asmr_matching import programme_windows


def test_expanded_context_requires_closer_match():
    vector = [0.0] * 8
    features = np.zeros((2, 8))
    context = {'vector': vector, 'label': 'tap', 'review': 'correct', 'context': True}
    assert programme_windows(features, [context], .4) == []
    assert programme_windows(features, [context], .6)[0]['distance'] == .5
    context['context'] = False
    assert programme_windows(features, [context], .4)[0]['distance'] == 0
