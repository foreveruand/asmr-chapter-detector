"""Read-only exploratory analysis; scores are not calibrated probabilities."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import tempfile

import numpy as np

from src.asmr_audio import SAMPLE_RATE, FEATURE_NAMES, AudioAnalysisError, _seconds, features_for_second
from src.asmr_detector import scan_pcm


def scan(video: str, ffmpeg: str = "ffmpeg", progress=None) -> tuple[np.ndarray, list]:
    command = [ffmpeg, "-nostdin", "-v", "error", "-threads", "1", "-i", video,
               "-map", "0:a:0", "-vn", "-ac", "2", "-ar", str(SAMPLE_RATE),
               "-af", "aresample=async=1:first_pts=0", "-f", "s16le", "-"]
    rows = []
    try:
        with tempfile.TemporaryFile() as errors:
            with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=errors) as process:
                assert process.stdout is not None
                def samples():
                    for pcm in _seconds(process.stdout):
                        rows.append(features_for_second(pcm))
                        if progress:
                            progress(len(rows))
                        yield pcm
                try:
                    _, impacts = scan_pcm(samples(), 0)
                except BaseException:
                    process.kill()
                    raise
                code = process.wait()
            if code:
                errors.seek(0)
                raise AudioAnalysisError(f"音频解码失败 ({code}): " + errors.read(4096).decode(errors="replace"))
    except OSError as exc:
        raise AudioAnalysisError(f"无法运行音频解码: {exc}") from exc
    if not rows:
        raise AudioAnalysisError("音频不足一秒或没有音频")
    return np.stack(rows), impacts


def stereo_candidates(features: np.ndarray) -> list[dict]:
    """Report sustained changes from nearly mono to independent stereo anywhere.

    Silence is excluded and no inference is made about the programme content.
    """
    results = []
    window = 60
    for sec in range(window, len(features) - window + 1, 10):
        before, after = features[sec-window:sec], features[sec:sec+window]
        valid_before = before[(before[:, 0] > -55) & (before[:, 7] < .5)]
        valid_after = after[(after[:, 0] > -55) & (after[:, 7] < .5)]
        if len(valid_before) < 30 or len(valid_after) < 30:
            continue
        b, a = np.median(valid_before, axis=0), np.median(valid_after, axis=0)
        if b[3] > .85 and b[2] < 2 and a[3] < .5 and a[2] > 4:
            if not results or sec - results[-1]["seconds"] >= 120:
                results.append({"seconds": sec, "before_correlation": round(float(b[3]), 3),
                                "after_correlation": round(float(a[3]), 3),
                                "after_channel_difference_db": round(float(a[2]), 1)})
    return results


def build_reference(paths: list[str], output: str, ffmpeg: str) -> None:
    # Uniform sampling bounds the library and avoids long recordings dominating it.
    samples = []
    for path in paths:
        features, _ = scan(path, ffmpeg)
        indices = np.linspace(0, len(features) - 1, min(len(features), 1800), dtype=int)
        samples.append(features[indices])
    data = np.concatenate(samples)
    with open(output, "xb") as stream:
        np.savez_compressed(stream, features=data, feature_names=np.asarray(FEATURE_NAMES))


def report(video: str, ffmpeg: str, reference: str | None = None) -> dict:
    features, impacts = scan(video, ffmpeg)
    library = None
    if reference:
        with np.load(reference, allow_pickle=False) as archive:
            if tuple(archive["feature_names"].tolist()) != FEATURE_NAMES:
                raise ValueError("正常样本特征版本不匹配")
            library = np.asarray(archive["features"], dtype=float)
        if library.ndim != 2 or library.shape[1] != len(FEATURE_NAMES) or not np.isfinite(library).all() or not len(library):
            raise ValueError("正常样本特征库无效")
    scale = np.array([10, 5, 10, .4, 1000, .2, .2, .5])
    events = []
    for start, end in impacts:
        item = {"start_sec": round(start, 2), "end_sec": round(end, 2)}
        if library is not None:
            row = features[min(int(start), len(features)-1)]
            distance = np.sqrt(np.sum(((library - row) / scale) ** 2, axis=1))
            item["normal_distance"] = round(float(np.min(distance)), 3)
        events.append(item)
    return {"calibrated": False, "duration_scanned_sec": len(features),
            "stereo_transition_candidates": stereo_candidates(features),
            "impact_candidates": events,
            "notice": "声学候选不是闲聊或掉落的确诊，需人工复核；正常样本距离并非概率。"}


def main() -> int:
    parser = argparse.ArgumentParser(description="只读 ASMR 声学报告及正常样本库")
    parser.add_argument("videos", nargs="+")
    parser.add_argument("--ffmpeg", default=os.getenv("ASMR_FFMPEG", "ffmpeg"))
    parser.add_argument("--build-reference", metavar="NPZ")
    parser.add_argument("--reference", metavar="NPZ")
    args = parser.parse_args()
    if args.build_reference and args.reference:
        parser.error("--build-reference 与 --reference 不能同时使用")
    if args.build_reference:
        build_reference(args.videos, args.build_reference, args.ffmpeg)
    else:
        if len(args.videos) != 1:
            parser.error("生成报告时只能指定一个视频")
        print(json.dumps(report(args.videos[0], args.ffmpeg, args.reference), ensure_ascii=False, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
