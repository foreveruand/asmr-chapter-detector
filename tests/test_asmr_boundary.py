import unittest
from unittest.mock import patch

import numpy as np

from src.asmr_audio import Transition
from src.asmr_boundary import rank_candidates, signature


class BoundaryTests(unittest.TestCase):
    def test_rank_and_no_sample_behaviour(self):
        before = [-40, 2, 1, .8, 500, .01, .02, 0]
        after = [-20, 7, 15, .1, 200, .01, .02, 0]
        features = np.tile(before, (600, 1)).astype(float)
        features[200:400] = after
        example = signature(features, 200)
        self.assertIsNotNone(example)
        candidates = [Transition(400, 10, {}), Transition(200, 1, {})]
        with patch('src.asmr_audio.find_transitions', return_value=candidates):
            ranked = rank_candidates(features, [example])
            self.assertEqual(ranked[0]['seconds'], 200)
            self.assertEqual(ranked[0]['distance'], 0)
            self.assertEqual(rank_candidates(features, []), [])

    def test_silence_and_insufficient_context_are_rejected(self):
        features = np.tile([-40, 2, 1, .8, 500, .01, .02, 0], (180, 1)).astype(float)
        self.assertIsNone(signature(features, 30))
        features[60:120, 7] = 1
        self.assertIsNone(signature(features, 60))


if __name__ == '__main__':
    unittest.main()
