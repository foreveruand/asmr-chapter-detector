import json
import os
import sqlite3
import time
import uuid
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from src import asmr_web
from src.asmr_web_emby import chapter_candidates, write_chapters


def candidate(ident, start, distance, label='声音'):
    return {'id': ident, 'start': start, 'label': '', 'review': 'pending', 'suggestion': json.dumps({
        'cross_matches': {'positive': {'label': label, 'distance': distance}}})}


def test_threshold_review_without_minimum_spacing():
    rows = [candidate(1, 10, 1), candidate(2, 189, .5), candidate(3, 369, 2), candidate(4, 800, 2.01),
            {'id': 5, 'start': 1000, 'label': '人工', 'review': 'correct', 'suggestion': ''},
            {'id': 6, 'start': 1200, 'label': '误报', 'review': 'false_positive', 'suggestion': ''}]
    result = chapter_candidates(rows, 2, 1300)
    assert [r['id'] for r in result['chapters']] == [1, 2, 3, 5]
    assert {r['id'] for r in result['skipped']} == {4, 6}


def test_uncalibrated_legacy_and_negative_rejected():
    row = candidate(1, 100, 1)
    old = json.loads(row['suggestion']); matches = old.pop('cross_matches')
    row['suggestion'] = json.dumps(old)
    assert not chapter_candidates([row], 2, 500)['chapters']
    old['cross_matches'] = matches
    old['cross_matches']['negative'] = {'label': '声音', 'distance': .9}
    row['suggestion'] = json.dumps(old)
    assert not chapter_candidates([row], 2, 500)['chapters']


def fake_thumbnail(command, **kwargs):
    assert command[command.index('-vf') + 1] == 'scale=-2:320'
    Path(command[-1]).write_bytes(b'jpeg')


@patch('src.asmr_web_emby.subprocess.run', side_effect=fake_thumbnail)
def test_emby_transaction_replace_and_rollback(mock_run, tmp_path):
    (tmp_path / 'data').mkdir()
    path = str(tmp_path / 'data' / 'library.db')
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE MediaItems (Id INTEGER, Path TEXT, guid BLOB)')
        db.execute('CREATE TABLE Chapters3 (ItemId INTEGER, ChapterIndex INTEGER, StartPositionTicks INTEGER, Name TEXT, ImagePath TEXT, ImageDateModified INTEGER, MarkerType INTEGER)')
        db.execute('INSERT INTO MediaItems VALUES (1, ?, ?)', ('/recording.mkv', uuid.UUID(int=1).bytes_le))
        db.execute("INSERT INTO Chapters3 VALUES (1, 0, 0, 'old', NULL, NULL, 0)")
    chapters = [{'start': 10, 'label': 'new'}, {'start': 190, 'label': 'next'}]
    write_chapters(path, '/recording.mkv', chapters)
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT StartPositionTicks,Name FROM Chapters3 ORDER BY ChapterIndex').fetchall() == [(100000000, 'new'), (1900000000, 'next')]
        assert all(row[0].startswith('%MetadataPath%/') and row[1] for row in db.execute('SELECT ImagePath,ImageDateModified FROM Chapters3'))
        db.execute("CREATE TRIGGER fail_insert BEFORE INSERT ON Chapters3 BEGIN SELECT RAISE(ABORT,'fail'); END")
    with pytest.raises(sqlite3.IntegrityError):
        write_chapters(path, '/recording.mkv', chapters)
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT count(*) FROM Chapters3').fetchone()[0] == 2
    with pytest.raises(ValueError):
        write_chapters(path, '/wrong.mkv', chapters)


@patch('src.asmr_web_emby.subprocess.run', side_effect=fake_thumbnail)
def test_web_preview_and_write(mock_run, tmp_path):
    folder = tmp_path / 'videos'; folder.mkdir()
    video = folder / 'recording.mkv'; video.write_bytes(b'fake')
    os.utime(video, (time.time()-300, time.time()-300))
    data = tmp_path / 'data'
    (tmp_path / 'emby').mkdir()
    emby = tmp_path / 'emby' / 'library.db'
    with sqlite3.connect(emby) as db:
        db.execute('CREATE TABLE MediaItems (Id INTEGER, Path TEXT, guid BLOB)')
        db.execute('CREATE TABLE Chapters3 (ItemId INTEGER, ChapterIndex INTEGER, StartPositionTicks INTEGER, Name TEXT, ImagePath TEXT, ImageDateModified INTEGER, MarkerType INTEGER)')
        db.execute('INSERT INTO MediaItems VALUES (?,?,?)', (1, str(video), uuid.UUID(int=1).bytes_le))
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
        with asmr_web.connect() as db:
            assert db.execute("SELECT count(*) FROM segments WHERE video_id=? AND kind='programme'", (vid,)).fetchone()[0] == 0
            assert '缺少同主播' in db.execute('SELECT error FROM videos WHERE id=?', (vid,)).fetchone()[0]


def test_scan_matches_and_merges_across_recording(tmp_path):
    import numpy as np
    from src import asmr_report
    folder = tmp_path / 'videos'; folder.mkdir()
    video = folder / 'recording.mkv'; video.write_bytes(b'fake')
    os.utime(video, (time.time() - 300, time.time() - 300))
    data = tmp_path / 'data'
    with patch.object(asmr_web, 'DATA', data), patch.object(asmr_web, 'DB', data / 'review.db'):
        asmr_web.init()
        asmr_web.private_json(asmr_web.config_file(), {'watch_dir': str(folder), 'merge_gap': 4})
        with asmr_web.connect() as db:
            profile = db.execute("INSERT INTO profiles(platform,name) VALUES('test','one')").lastrowid
            stat = video.stat()
            vid = db.execute("INSERT INTO videos(path,profile_id,status,size,mtime,updated) VALUES(?,?,'queued',?,?,?)", (str(video), profile, stat.st_size, stat.st_mtime, time.time())).lastrowid
            other = db.execute("INSERT INTO videos(path,profile_id,size,mtime,updated) VALUES('other',?,0,0,1)", (profile,)).lastrowid
            db.executemany("INSERT INTO segments(video_id,start,end,kind,review,label,features) VALUES(?,0,2,'manual','correct',?,?)",
                           [(other, 'A', json.dumps([0]*8)), (other, 'B', json.dumps([30]+[0]*7))])
        features = np.zeros((12, 8)); features[4:8, 0] = 30
        with patch.object(asmr_report, 'scan', return_value=(features, [])), patch.object(asmr_web, 'ffmpeg', return_value='ffmpeg'), patch('src.asmr_detector.FrameExtractor.probe_duration', return_value=12):
            asmr_web.scan_job(vid)
        with asmr_web.connect() as db:
            row = db.execute("SELECT start,end,suggestion FROM segments WHERE video_id=? AND kind='programme'", (vid,)).fetchone()
        assert (row['start'], row['end']) == (0, 12)
        assert [part['label'] for part in json.loads(row['suggestion'])['parts']] == ['A', 'B', 'A']


def test_real_ffmpeg_thumbnail_and_failure_are_transactional(tmp_path):
    import imageio_ffmpeg
    executable = imageio_ffmpeg.get_ffmpeg_exe()
    video = tmp_path / 'video.mkv'
    subprocess.run([executable, '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
                    'color=c=blue:s=640x360:r=2:d=2', '-c:v', 'mpeg4', '-y', str(video)], check=True)
    data = tmp_path / 'data'; data.mkdir()
    db_path = data / 'library.db'
    with sqlite3.connect(db_path) as db:
        db.execute('CREATE TABLE MediaItems (Id INTEGER, Path TEXT, guid BLOB)')
        db.execute('CREATE TABLE Chapters3 (ItemId INTEGER, ChapterIndex INTEGER, StartPositionTicks INTEGER, Name TEXT, ImagePath TEXT, ImageDateModified INTEGER, MarkerType INTEGER)')
        db.execute('INSERT INTO MediaItems VALUES (1,?,?)', (str(video), uuid.UUID(int=1).bytes_le))
        db.execute("INSERT INTO Chapters3 VALUES (1,0,0,'old',NULL,NULL,0)")
    with pytest.raises(ValueError, match='图片提取失败'):
        write_chapters(str(db_path), str(video), [{'start': 100, 'label': 'new'}], ffmpeg=executable)
    with sqlite3.connect(db_path) as db:
        assert db.execute('SELECT Name FROM Chapters3').fetchall() == [('old',)]
    write_chapters(str(db_path), str(video), [{'start': 0, 'label': 'new'}], ffmpeg=executable)
    with sqlite3.connect(db_path) as db:
        name, image = db.execute('SELECT Name,ImagePath FROM Chapters3').fetchone()
    assert name == 'new'
    actual = tmp_path / 'metadata' / image.removeprefix('%MetadataPath%/')
    probe = subprocess.run([executable, '-i', str(actual), '-f', 'null', '-'], capture_output=True, text=True)
    assert probe.returncode == 0
    assert '568x320' in probe.stderr
