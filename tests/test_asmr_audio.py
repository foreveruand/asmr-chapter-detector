import io
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np

from src import asmr_audio


class AudioFeaturesTests(unittest.TestCase):
    def test_silence_has_finite_features(self):
        result = asmr_audio.features_for_second(np.zeros((16000, 2), dtype=np.int16))
        self.assertTrue(np.isfinite(result).all())
        self.assertEqual(result[-1], 1.0)

    def test_stereo_measurements_detect_imbalance(self):
        t = np.arange(16000) / 16000
        signal = (np.sin(2 * np.pi * 1000 * t) * 10000).astype(np.int16)
        result = asmr_audio.features_for_second(np.column_stack((signal, signal // 10)))
        self.assertAlmostEqual(result[2], 20, delta=0.1)
        self.assertAlmostEqual(result[3], 1, delta=0.01)
        self.assertAlmostEqual(result[4], 1000, delta=20)

    def test_pipe_short_reads_preserve_second_boundaries(self):
        class ShortReader(io.BytesIO):
            def read(self, size=-1):
                return super().read(min(size, 319))

        pcm = np.arange(32000 * 2, dtype='<i2').reshape(-1, 2)
        seconds = list(asmr_audio._seconds(ShortReader(pcm.tobytes())))
        self.assertEqual(len(seconds), 2)
        np.testing.assert_array_equal(np.concatenate(seconds), pcm)

    def test_transitions_are_candidates_and_silence_is_excluded(self):
        features = np.tile([-20, 2, 1, 0.1, 1000, 0.1, 0.1, 0], (300, 1))
        features[150:, 0] = -35
        features[150:, 3] = 0.9
        transitions = asmr_audio.find_transitions(features)
        self.assertEqual(len(transitions), 1)
        self.assertLessEqual(abs(transitions[0].seconds - 150), 2)
        self.assertIn('level_db', transitions[0].evidence)
        features[150:, 0] = -80
        features[150:, -1] = 1
        self.assertEqual(asmr_audio.find_transitions(features), [])

    def test_constant_or_short_audio_has_no_transitions(self):
        values = np.tile([-20, 2, 1, 0.1, 1000, 0.1, 0.1, 0], (240, 1))
        self.assertEqual(asmr_audio.find_transitions(values), [])
        self.assertEqual(asmr_audio.find_transitions(values[:120]), [])

    @unittest.skipUnless(shutil.which('ffmpeg'), 'ffmpeg unavailable')
    def test_decoder_failure_is_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(asmr_audio.AudioAnalysisError):
                asmr_audio.extract_features(str(Path(directory) / 'missing.mkv'))

    @unittest.skipUnless(shutil.which('ffmpeg'), 'ffmpeg unavailable')
    def test_decode_actual_audio(self):
        with tempfile.TemporaryDirectory() as directory:
            wav = str(Path(directory) / 'tone.wav')
            subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                            'sine=frequency=1000:duration=2', '-y', wav], check=True)
            features = asmr_audio.extract_features(wav)
            self.assertEqual(features.shape, (2, len(asmr_audio.FEATURE_NAMES)))
            self.assertEqual(asmr_audio.analyze_audio_candidates(wav), [])


if __name__ == '__main__':
    unittest.main()
