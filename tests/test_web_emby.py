import json
import os
import sqlite3
import time
from unittest.mock import patch

import pytest

from src import asmr_web
from src.asmr_web_emby import chapter_candidates, write_chapters


def candidate(ident, start, distance, label='声音'):
    return {'id': ident, 'start': start, 'label': '', 'review': 'pending', 'suggestion': json.dumps({
        'cross_matches': {'positive': {'label': label, 'distance': distance}}})}


def test_threshold_review_and_three_minute_spacing():
    rows = [candidate(1, 10, 1), candidate(2, 189, .5), candidate(3, 369, 2), candidate(4, 800, 2.01),
            {'id': 5, 'start': 1000, 'label': '人工', 'review': 'correct', 'suggestion': ''},
            {'id': 6, 'start': 1200, 'label': '误报', 'review': 'false_positive', 'suggestion': ''}]
    result = chapter_candidates(rows, 2, 1300)
    assert [r['id'] for r in result['chapters']] == [2, 3, 5]
    assert {r['id'] for r in result['skipped']} == {1, 4, 6}


def test_uncalibrated_legacy_and_negative_rejected():
    row = candidate(1, 100, 1)
    old = json.loads(row['suggestion']); matches = old.pop('cross_matches')
    row['suggestion'] = json.dumps(old)
    assert not chapter_candidates([row], 2, 500)['chapters']
    old['cross_matches'] = matches
    old['cross_matches']['negative'] = {'label': '声音', 'distance': .9}
    row['suggestion'] = json.dumps(old)
    assert not chapter_candidates([row], 2, 500)['chapters']


def test_emby_transaction_replace_and_rollback(tmp_path):
    path = str(tmp_path / 'library.db')
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE MediaItems (Id INTEGER, Path TEXT)')
        db.execute('CREATE TABLE Chapters3 (ItemId INTEGER, ChapterIndex INTEGER, StartPositionTicks INTEGER, Name TEXT, ImagePath TEXT, ImageDateModified INTEGER, MarkerType INTEGER)')
        db.execute('INSERT INTO MediaItems VALUES (1, ?)', ('/recording.mkv',))
        db.execute("INSERT INTO Chapters3 VALUES (1, 0, 0, 'old', NULL, NULL, 0)")
    chapters = [{'start': 10, 'label': 'new'}, {'start': 190, 'label': 'next'}]
    write_chapters(path, '/recording.mkv', chapters)
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT StartPositionTicks,Name FROM Chapters3 ORDER BY ChapterIndex').fetchall() == [(100000000, 'new'), (1900000000, 'next')]
        db.execute("CREATE TRIGGER fail_insert BEFORE INSERT ON Chapters3 BEGIN SELECT RAISE(ABORT,'fail'); END")
    with pytest.raises(sqlite3.IntegrityError):
        write_chapters(path, '/recording.mkv', chapters)
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT count(*) FROM Chapters3').fetchone()[0] == 2
    with pytest.raises(ValueError):
        write_chapters(path, '/wrong.mkv', chapters)


def test_web_preview_and_write(tmp_path):
    folder = tmp_path / 'videos'; folder.mkdir()
    video = folder / 'recording.mkv'; video.write_bytes(b'fake')
    os.utime(video, (time.time()-300, time.time()-300))
    data = tmp_path / 'data'
    emby = tmp_path / 'library.db'
    with sqlite3.connect(emby) as db:
        db.execute('CREATE TABLE MediaItems (Id INTEGER, Path TEXT)')
        db.execute('CREATE TABLE Chapters3 (ItemId INTEGER, ChapterIndex INTEGER, StartPositionTicks INTEGER, Name TEXT, ImagePath TEXT, ImageDateModified INTEGER, MarkerType INTEGER)')
        db.execute('INSERT INTO MediaItems VALUES (?,?)', (1, str(video)))
    with patch.object(asmr_web, 'DATA', data), patch.object(asmr_web, 'DB', data / 'review.db'), patch('src.asmr_detector.FrameExtractor.probe_duration', return_value=1000), patch.object(asmr_web, 'ffmpeg', return_value='ffmpeg'):
        asmr_web.init()
        asmr_web.private_json(asmr_web.config_file(), {'watch_dir': str(folder), 'emby_db': str(emby)})
        with asmr_web.connect() as db:
            stat = video.stat()
            vid = db.execute("INSERT INTO videos(path,status,size,mtime,updated) VALUES(?,'done',?,?,?)", (str(video), stat.st_size, stat.st_mtime, time.time())).lastrowid
            db.execute("INSERT INTO segments(video_id,start,end,kind,review,label) VALUES(?,100,101,'manual','correct','start')", (vid,))
        assert len(asmr_web.emby_chapters(vid)['chapters']) == 1
        assert '未刷新' in asmr_web.emby_chapters(vid, write=True)['refresh']
        with sqlite3.connect(emby) as db:
            assert db.execute('SELECT Name FROM Chapters3').fetchall() == [('start',)]


def test_scan_triggers_auto_write_only_when_enabled(tmp_path):
    import numpy as np
    from src import asmr_report
    folder = tmp_path / 'videos'; folder.mkdir()
    video = folder / 'recording.mkv'; video.write_bytes(b'fake')
    os.utime(video, (time.time()-300, time.time()-300))
    data = tmp_path / 'data'
    with patch.object(asmr_web, 'DATA', data), patch.object(asmr_web, 'DB', data / 'review.db'):
        asmr_web.init()
        asmr_web.private_json(asmr_web.config_file(), {'watch_dir': str(folder), 'emby_auto': True})
        with asmr_web.connect() as db:
            stat = video.stat()
            vid = db.execute("INSERT INTO videos(path,status,size,mtime,updated) VALUES(?,'queued',?,?,?)", (str(video), stat.st_size, stat.st_mtime, time.time())).lastrowid
        with patch.object(asmr_report, 'scan', return_value=(np.zeros((3, 8)), [])), patch.object(asmr_report, 'stereo_candidates', return_value=[]), patch.object(asmr_web, 'ffmpeg', return_value='ffmpeg'), patch.object(asmr_web, 'emby_chapters', return_value={'chapters': []}) as write:
            asmr_web.scan_job(vid)
            write.assert_called_once_with(vid, write=True)
