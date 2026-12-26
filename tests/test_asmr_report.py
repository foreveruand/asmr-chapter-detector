import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from src import asmr_detector, asmr_profiles, asmr_report


class ReportTests(unittest.TestCase):
    def test_stereo_transition_anywhere_and_excludes_silence(self):
        data = np.tile([-20, 2, .1, .95, 1000, .1, .1, 0], (3000, 1))
        data[2400:, 2] = 15
        data[2400:, 3] = .1
        hits = asmr_report.stereo_candidates(data)
        self.assertTrue(any(abs(item["seconds"] - 2400) <= 30 for item in hits))
        data[2400:, 0] = -120
        data[2400:, 7] = 1
        self.assertEqual(asmr_report.stereo_candidates(data), [])

    def test_profiles_are_per_platform_and_broadcaster(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'profiles.json'
            path.write_text(json.dumps({"profiles": [{"platform": "test", "name": "alice", "ocr": {
                "strong_keywords": ["Good Bye"], "weak_keywords": [], "dark_screen": False}}]}))
            found = asmr_profiles.load_profile('[2026][test][alice]x.mkv', str(path))
            self.assertTrue(asmr_detector.match_keywords('Good Bye', found['ocr'])[1])
            self.assertFalse(asmr_detector.match_keywords('default phrase', found['ocr'])[1])
            self.assertEqual(asmr_profiles.load_profile('[2026][other][alice]x.mkv', str(path)), {})
            with unittest.mock.patch.object(asmr_detector, 'STRONG_KEYWORDS', ('default phrase',)):
                self.assertTrue(asmr_detector.match_keywords('default phrase')[1])

    def test_invalid_and_duplicate_profiles_fail_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'profiles.json'
            row = {"platform": "test", "name": "alice", "ocr": {"strong_keywords": [""]}}
            path.write_text(json.dumps({"profiles": [row]}))
            with self.assertRaises(ValueError):
                asmr_profiles.load_profile('[2026][test][alice]x.mkv', str(path))
            path.write_text(json.dumps({"profiles": [row, row]}))
            with self.assertRaises(ValueError):
                asmr_profiles.load_profile('[2026][test][alice]x.mkv', str(path))


if __name__ == '__main__':
    unittest.main()
