"""Lightweight audio feature extraction and change-point candidates.

The candidates describe acoustic changes only.  Their scores are not
probabilities and cannot identify ASMR without independently labelled data.
"""

from __future__ import annotations

from dataclasses import dataclass
import subprocess
import tempfile
from typing import BinaryIO, Iterator

import numpy as np


SAMPLE_RATE = 16000
FEATURE_NAMES = (
    "level_db", "level_variation_db", "channel_difference_db", "correlation",
    "spectral_centroid_hz", "high_frequency_ratio", "spectral_flatness", "silence_ratio",
)


class AudioAnalysisError(RuntimeError):
    """The audio could not be decoded for analysis."""


@dataclass(frozen=True)
class Transition:
    seconds: int
    strength: float
    evidence: dict[str, float]


def _seconds(stream: BinaryIO) -> Iterator[np.ndarray]:
    """Read complete stereo seconds even when the pipe returns short reads."""
    size = SAMPLE_RATE * 2 * 2
    pending = bytearray()
    while True:
        chunk = stream.read(size)
        if not chunk:
            break
        pending.extend(chunk)
        while len(pending) >= size:
            yield np.frombuffer(bytes(pending[:size]), dtype="<i2").reshape(-1, 2)
            del pending[:size]
    # The trailing partial second has no full-second timestamp and is ignored.


def features_for_second(samples: np.ndarray) -> np.ndarray:
    """Return acoustic measurements for one second of stereo 16-bit PCM."""
    pcm = np.asarray(samples, dtype=np.float32) / 32768.0
    if pcm.shape != (SAMPLE_RATE, 2):
        raise ValueError("expected one second of stereo PCM")
    power = np.mean(pcm * pcm, axis=0, dtype=np.float64)
    level = 10 * np.log10(np.mean(power) + 1e-12)
    difference = abs(10 * np.log10((power[0] + 1e-12) / (power[1] + 1e-12)))
    blocks = pcm.reshape(10, SAMPLE_RATE // 10, 2)
    block_levels = 10 * np.log10(np.mean(blocks * blocks, axis=(1, 2)) + 1e-12)
    variation = float(np.std(block_levels))
    silence = float(np.mean(block_levels < -55))
    centered = pcm - np.mean(pcm, axis=0)
    norm = float(np.sqrt(np.sum(centered[:, 0] ** 2) * np.sum(centered[:, 1] ** 2)))
    correlation = float(np.sum(centered[:, 0] * centered[:, 1]) / norm) if norm > 1e-10 else 0.0

    # Average the power spectrum of independent 32 ms windows in both channels.
    frames = pcm[: (SAMPLE_RATE // 512) * 512].reshape(-1, 512, 2)
    spectrum = np.fft.rfft(frames * np.hanning(512)[None, :, None], axis=1)
    spectral_power = np.mean(np.abs(spectrum) ** 2, axis=(0, 2))[1:]
    frequencies = np.fft.rfftfreq(512, 1 / SAMPLE_RATE)[1:]
    total_power = float(np.sum(spectral_power))
    if total_power <= 1e-12:
        centroid = high_ratio = flatness = 0.0
    else:
        centroid = float(np.dot(frequencies, spectral_power) / total_power)
        high_ratio = float(np.sum(spectral_power[frequencies >= 4000]) / total_power)
        flatness = float(np.exp(np.mean(np.log(spectral_power + 1e-12))) / (np.mean(spectral_power) + 1e-12))
    return np.array((level, variation, difference, correlation, centroid, high_ratio, flatness, silence))


def extract_features(video_path: str, ffmpeg: str = "ffmpeg") -> np.ndarray:
    """Decode the first audio stream and return one feature row per second.

    A failed decoder invalidates the entire analysis.  stderr is stored in a
    temporary file so a verbose decoder cannot deadlock on a full pipe.
    """
    command = [ffmpeg, "-nostdin", "-v", "error", "-i", video_path,
               "-map", "0:a:0", "-vn", "-ac", "2", "-ar", str(SAMPLE_RATE),
               "-af", "aresample=async=1:first_pts=0", "-f", "s16le", "-"]
    rows: list[np.ndarray] = []
    try:
        with tempfile.TemporaryFile() as errors:
            with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=errors) as proc:
                assert proc.stdout is not None
                rows.extend(features_for_second(pcm) for pcm in _seconds(proc.stdout))
                code = proc.wait()
            if code:
                errors.seek(0)
                detail = errors.read(4096).decode("utf-8", errors="replace").strip()
                raise AudioAnalysisError(f"音频解码失败（退出码 {code}）：{detail}")
    except OSError as exc:
        raise AudioAnalysisError(f"无法运行音频解码：{exc}") from exc
    if not rows:
        raise AudioAnalysisError("音频不足一秒或没有音频数据")
    return np.stack(rows)


def find_transitions(features: np.ndarray) -> list[Transition]:
    """Find sustained acoustic changes, without labelling them as ASMR.

    Windows are compared at five-second intervals.  A local maximum is refined
    at one-second resolution.  The score expresses how many features changed
    relative to their variation in this recording, not detection confidence.
    """
    values = np.asarray(features, dtype=float)
    if values.ndim != 2 or values.shape[1] != len(FEATURE_NAMES):
        raise ValueError("invalid audio feature matrix")
    if not np.all(np.isfinite(values)):
        raise ValueError("audio features must be finite")
    window = 60
    if len(values) < 2 * window + 1:
        return []
    # Absolute floors prevent tiny numerical changes from dominating a score.
    floors = np.array([5.0, 2.0, 4.0, 0.2, 400.0, 0.08, 0.08, 0.2])
    spread = 1.4826 * np.median(np.abs(values - np.median(values, axis=0)), axis=0)
    scales = np.maximum(spread, floors)

    def score_at(second: int) -> tuple[float, np.ndarray] | None:
        before = np.median(values[second - window:second], axis=0)
        after = np.median(values[second:second + window], axis=0)
        if before[0] < -55 or after[0] < -55 or before[7] >= 0.5 or after[7] >= 0.5:
            return None
        delta = after - before
        normalized = np.abs(delta) / scales
        if np.count_nonzero(normalized >= 1) < 2:
            return None
        # A sustained step has a wide plateau under a median comparison.
        # Use the immediate neighbourhood to locate the step within it.
        local_delta = np.median(values[second:second + 5], axis=0) - np.median(values[second - 5:second], axis=0)
        local_strength = np.sum(np.minimum(np.abs(local_delta) / scales, 4))
        return float(np.sum(np.minimum(normalized, 4)) + 0.01 * local_strength), delta

    coarse: list[tuple[int, float]] = []
    for second in range(window, len(values) - window + 1, 5):
        item = score_at(second)
        if item is not None:
            coarse.append((second, item[0]))
    # Select local peaks with a 60-second exclusion radius, strongest first.
    peaks: list[Transition] = []
    for second, _ in sorted(coarse, key=lambda item: item[1], reverse=True):
        if any(abs(second - peak.seconds) < 60 for peak in peaks):
            continue
        candidates = []
        for point in range(max(window, second - 5), min(len(values) - window, second + 5) + 1):
            scored = score_at(point)
            if scored is not None:
                candidates.append((scored[0], point, scored[1]))
        if candidates:
            strength, point, delta = max(candidates, key=lambda item: item[0])
            evidence = {name: float(change) for name, change in zip(FEATURE_NAMES, delta)}
            peaks.append(Transition(point, strength, evidence))
    return sorted(peaks, key=lambda item: item.seconds)


def analyze_audio_candidates(video_path: str, ffmpeg: str = "ffmpeg") -> list[dict]:
    """Return JSON-serializable acoustic change candidates, not ASMR labels."""
    transitions = find_transitions(extract_features(video_path, ffmpeg))
    return [{"seconds": item.seconds, "strength": item.strength, "evidence": item.evidence}
            for item in transitions]
