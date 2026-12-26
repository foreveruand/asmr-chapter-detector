"""Experimental chapter selection and transactional Emby chapter replacement."""
import json
import math
import os
import sqlite3

MIN_INTERVAL = 180
TICKS = 10_000_000


def chapter_candidates(rows, threshold, duration):
    """Use confirmed labels or experimental nearest-positive distance, not probability."""
    eligible, skipped = [], []
    for row in rows:
        row = dict(row)
        start = row['start']
        label = row['label']
        reason, distance = '', 0.0
        if not isinstance(start, (int, float)) or not math.isfinite(start) or not 0 <= start < duration:
            reason = '时间超出录播范围'
        elif row['review'] in ('correct', 'missed') and label:
            pass
        elif row['review'] != 'pending':
            reason = '未确认或标为误报'
        else:
            try:
                suggestion = json.loads(row['suggestion'])
                matches = suggestion['cross_matches']
                positive = matches['positive']
                label, distance = positive['label'], float(positive['distance'])
                negative = matches.get('negative')
                # Negative distances are only comparable for the same label.
                if not label or not math.isfinite(distance) or distance < 0 or distance > threshold:
                    reason = '距离超过门槛或缺少标签'
                elif negative and negative['label'] == label and float(negative['distance']) <= distance:
                    reason = '更接近误报样本'
            except (TypeError, ValueError, KeyError):
                reason = '缺少可判定的样本距离'
        item = {'id': row['id'], 'start': start, 'label': label, 'distance': distance,
                'confirmed': row['review'] in ('correct', 'missed')}
        if reason:
            skipped.append({**item, 'reason': reason})
        else:
            eligible.append(item)
    # Confirmed annotations win conflicts, then nearest candidates; output is chronological.
    selected = []
    for item in sorted(eligible, key=lambda x: (not x['confirmed'], x['distance'], x['start'], x['id'])):
        if any(abs(item['start'] - other['start']) < MIN_INTERVAL for other in selected):
            skipped.append({**item, 'reason': '与更高优先级章节间隔不足 180 秒'})
        else:
            selected.append(item)
    return {'chapters': sorted(selected, key=lambda x: x['start']), 'skipped': skipped}


def write_chapters(db_path, video_path, chapters):
    """Replace chapters atomically, without creating backups or touching thumbnails."""
    if not chapters:
        raise ValueError('没有符合条件的章节')
    if not os.path.isfile(db_path):
        raise ValueError('Emby 数据库不存在')
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.execute('BEGIN IMMEDIATE')
        paths = {os.path.normpath(video_path), os.path.normpath(video_path).replace('/', '\\')}
        matches = conn.execute('SELECT Id FROM MediaItems WHERE Path IN (?,?)', tuple(paths) if len(paths) == 2 else (next(iter(paths)), next(iter(paths)))).fetchall()
        if len(matches) != 1:
            raise ValueError('Emby 条目不存在或路径匹配不唯一')
        item = matches[0][0]
        conn.execute('DELETE FROM Chapters3 WHERE ItemId=?', (item,))
        conn.executemany('INSERT INTO Chapters3 (ItemId,ChapterIndex,StartPositionTicks,Name,ImagePath,ImageDateModified,MarkerType) VALUES (?,?,?,?,NULL,NULL,0)',
                         [(item, i, int(c['start'] * TICKS), c['label']) for i, c in enumerate(chapters)])
        saved = conn.execute('SELECT StartPositionTicks,Name FROM Chapters3 WHERE ItemId=? ORDER BY ChapterIndex', (item,)).fetchall()
        if saved != [(int(c['start'] * TICKS), c['label']) for c in chapters]:
            raise ValueError('章节回读校验失败')
        conn.commit()
        return item
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()
