"""Experimental chapter selection and transactional Emby chapter replacement."""
import json
import math
import os
import sqlite3
import subprocess
import time
import uuid
from pathlib import Path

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
    # Confirmed annotations win exact timestamp conflicts, then nearest candidates.
    selected = []
    for item in sorted(eligible, key=lambda x: (not x['confirmed'], x['distance'], x['start'], x['id'])):
        if any(int(item['start'] * TICKS) == int(other['start'] * TICKS) for other in selected):
            skipped.append({**item, 'reason': '与更高优先级章节时间相同'})
        else:
            selected.append(item)
    return {'chapters': sorted(selected, key=lambda x: x['start']), 'skipped': skipped}


def write_chapters(db_path, video_path, chapters, ffmpeg='ffmpeg'):
    """Prepare thumbnails, then atomically replace all chapters for the item."""
    if not chapters:
        raise ValueError('没有符合条件的章节')
    if not os.path.isfile(db_path):
        raise ValueError('Emby 数据库不存在')
    conn = sqlite3.connect(db_path, timeout=30)
    created = []
    committed = False
    try:
        paths = {os.path.normpath(video_path), os.path.normpath(video_path).replace('/', '\\')}
        matches = conn.execute('SELECT Id,guid FROM MediaItems WHERE Path IN (?,?)', tuple(paths) if len(paths) == 2 else (next(iter(paths)), next(iter(paths)))).fetchall()
        if len(matches) != 1:
            raise ValueError('Emby 条目不存在或路径匹配不唯一')
        item, guid = matches[0]
        try:
            key = uuid.UUID(bytes_le=guid).hex
        except (TypeError, ValueError, AttributeError):
            raise ValueError('无法确定 Emby 元数据目录，未写入章节')
        prefix = f'%MetadataPath%/library/{key[:2]}/{key}/chapters/asmr-web-'
        directory = Path(db_path).resolve().parent.parent / 'metadata' / 'library' / key[:2] / key / 'chapters'
        directory.mkdir(parents=True, exist_ok=True)
        prepared = []
        for chapter in chapters:
            ticks = int(chapter['start'] * TICKS)
            name = f'asmr-web-{uuid.uuid4().hex}.jpg'
            target = directory / name
            created.append(target)
            try:
                subprocess.run([ffmpeg, '-nostdin', '-v', 'error', '-ss', str(chapter['start']),
                                '-i', video_path, '-frames:v', '1', '-vf', 'scale=-2:320',
                                '-q:v', '2', '-y', str(target)], check=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=60)
                if not target.is_file() or target.stat().st_size == 0:
                    raise ValueError('章节图片为空')
            except (OSError, subprocess.SubprocessError, ValueError) as exc:
                raise ValueError('章节图片提取失败，未写入章节') from exc
            prepared.append((ticks, chapter['label'], prefix + name.removeprefix('asmr-web-'), int(time.time()), 0))
        conn.execute('BEGIN IMMEDIATE')
        merged = sorted(prepared, key=lambda r: r[0])
        conn.execute('DELETE FROM Chapters3 WHERE ItemId=?', (item,))
        conn.executemany('INSERT INTO Chapters3 (ItemId,ChapterIndex,StartPositionTicks,Name,ImagePath,ImageDateModified,MarkerType) VALUES (?,?,?,?,?,?,?)',
                         [(item, i, *row) for i, row in enumerate(merged)])
        saved = conn.execute('SELECT StartPositionTicks,Name,ImagePath,ImageDateModified,MarkerType FROM Chapters3 WHERE ItemId=? ORDER BY ChapterIndex', (item,)).fetchall()
        if saved != merged:
            raise ValueError('章节回读校验失败')
        conn.commit()
        committed = True
        return item
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()
        if not committed:
            for path in created:
                path.unlink(missing_ok=True)
