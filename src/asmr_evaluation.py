"""Read-only leave-one-recording-out evaluation of reviewed samples.

Run: python -m src.asmr_evaluation /path/to/review.db --threshold 2
The threshold is experimental, not a calibrated confidence or production rule.
"""
import argparse
import json
import math
import sqlite3
from pathlib import Path

from src.asmr_matching import compare, sample_vector


def precision_lower_bound(tp, fp):
    """95% Wilson lower bound for the observed sample-level precision."""
    total = tp + fp
    if not total:
        return None
    z = 1.959963984540054
    p = tp / total
    return max(0.0, (p + z * z / (2 * total) - z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total))) / (1 + z * z / total))


def evaluate(rows, threshold):
    samples = []
    for row in rows:
        vector = sample_vector(row['features'])
        if vector is not None and row['label'] and row['review'] in ('correct', 'missed', 'false_positive'):
            samples.append({**dict(row), 'vector': vector})
    counts = {}
    profiles = {}
    skipped = 0
    for sample in samples:
        refs = [r for r in samples if r['profile_id'] == sample['profile_id'] and r['video_id'] != sample['video_id']]
        matches = compare(sample['vector'], refs).get(sample['label'], {})
        if 'positive' not in matches:
            skipped += 1
            continue
        predicted = matches['positive'] <= threshold and matches['positive'] < matches.get('negative', float('inf'))
        truth = sample['review'] != 'false_positive'
        group = counts.setdefault(sample['label'], {'tp': 0, 'fp': 0, 'fn': 0, 'tn': 0})
        result = 'tp' if predicted and truth else 'fp' if predicted else 'fn' if truth else 'tn'
        group[result] += 1
        profile = profiles.setdefault(sample['profile_id'], {})
        profile_group = profile.setdefault(sample['label'], {'tp': 0, 'fp': 0, 'fn': 0, 'tn': 0, 'recordings': set()})
        profile_group[result] += 1
        profile_group['recordings'].add(sample['video_id'])
    for group in list(counts.values()) + [group for profile in profiles.values() for group in profile.values()]:
        tp, fp, fn = group['tp'], group['fp'], group['fn']
        group['precision'] = tp / (tp + fp) if tp + fp else None
        group['precision_lower_95'] = precision_lower_bound(tp, fp)
        group['recall'] = tp / (tp + fn) if tp + fn else None
        group['false_positive_rate'] = fp / (fp + group['tn']) if fp + group['tn'] else None
        if 'recordings' in group:
            group['recordings'] = len(group['recordings'])
    return {'method': 'leave-one-recording-out-v1', 'threshold': threshold, 'samples': len(samples), 'skipped_no_other_recording_positive': skipped, 'labels': counts, 'profiles': profiles,
            'limitations': '仅评估已有标注样本，不评估实际候选生成、未标注片段或章节边界；样本可能相关，置信下限不代表线上保证，不能用于自动写入。'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('database')
    parser.add_argument('--threshold', type=float, required=True)
    args = parser.parse_args()
    if not 0 <= args.threshold < float('inf'):
        parser.error('threshold must be finite and non-negative')
    uri = Path(args.database).resolve().as_uri() + '?mode=ro'
    with sqlite3.connect(uri, uri=True) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("SELECT s.video_id,v.profile_id,s.label,s.review,s.features FROM segments s JOIN videos v ON v.id=s.video_id WHERE v.profile_id IS NOT NULL AND s.features IS NOT NULL AND s.review_batch IS NULL").fetchall()
    print(json.dumps(evaluate(rows, args.threshold), ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
