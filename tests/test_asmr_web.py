import io
import json
import os
import queue
import sqlite3
import subprocess
from pathlib import Path
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from unittest.mock import patch

from src import asmr_web as web


def set_password_for_test(server, password="test123456"):
    """为测试服务器设置 Web 密码（通过直接操作数据库）。"""
    conn = web.connect()
    from src import auth as auth_mod
    auth_mod.set_web_password(conn, password)
    conn.close()


def login_for_test(server, username="admin", password="test123456"):
    """为测试服务器登录并返回 Cookie 头值。"""
    conn = web.connect()
    from src import auth as auth_mod
    session_id = auth_mod.create_session(conn, username)
    conn.close()
    return f"auth_session={session_id}"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request_without_redirect(url, data=None, headers=None):
    req = urllib.request.Request(url, data=data, headers=headers or {})
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req) as result:
            return result.status, result.headers, result.read()
    except urllib.error.HTTPError as error:
        return error.code, error.headers, error.read()


class WebTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.data = patch.object(web, "DATA", root / "data")
        self.db = patch.object(web, "DB", root / "data" / "review.db")
        self.data.start(); self.db.start()
        self.addCleanup(self.data.stop); self.addCleanup(self.db.stop)
        web.init()
        self.root = root

    def test_enqueue_creates_profile_and_rejects_outside(self):
        folder = self.root / 'recordings'; folder.mkdir()
        file = folder / '[2026][example][person]recording.flac'; file.write_bytes(b'fake')
        os.utime(file, (time.time()-300, time.time()-300))
        with web.connect() as db:
            db.execute("INSERT INTO settings VALUES('watch_dir',?)", (str(folder),))
        with patch.object(web.WORK, 'put') as put:
            video_id = web.enqueue(file)
            self.assertEqual(web.enqueue(file), video_id)
            put.assert_called_once()
        with web.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM profiles').fetchone()[0], 1)
        outside = self.root / 'outside.flac'; outside.write_bytes(b'fake')
        with self.assertRaises(ValueError):
            web.enqueue(outside)

    def test_restart_requeues_interrupted_scan_and_preserves_annotations(self):
        with web.connect() as db:
            video = db.execute("INSERT INTO videos(path,status,size,mtime,updated) VALUES('/example.flac','running',1,1,1)").lastrowid
            db.execute("INSERT INTO segments(video_id,start,end,kind,review) VALUES(?,0,1,'manual','missed')", (video,))
            db.execute("INSERT INTO scan_history(video_id,status,started) VALUES(?,'running',1)", (video,))
        with patch.object(web.WORK, 'put') as put:
            web.init()
            put.assert_called_once_with(('scan', video))
        with web.connect() as db:
            self.assertEqual(db.execute('SELECT status FROM videos').fetchone()[0], 'queued')
            self.assertEqual(db.execute('SELECT status FROM scan_history').fetchone()[0], 'interrupted')
            self.assertEqual(db.execute('SELECT count(*) FROM segments').fetchone()[0], 1)

    def test_cancelled_scan_progress_stops(self):
        with web.connect() as db:
            video = db.execute("INSERT INTO videos(path,status,size,mtime,updated) VALUES('/example.flac','cancelling',1,1,1)").lastrowid
        with self.assertRaises(web.ScanCancelled):
            web.scan_progress(video, 5)

    def test_progress_updates_and_restore_rejects_feature_work(self):
        with web.connect() as db:
            video = db.execute("INSERT INTO videos(path,status,size,mtime,updated) VALUES('/example.flac','running',1,1,1)").lastrowid
        web.scan_progress(video, 5)
        with web.connect() as db:
            self.assertEqual(db.execute('SELECT progress_seconds FROM videos').fetchone()[0], 5)
            db.execute("UPDATE videos SET status='done'")
            db.execute("INSERT INTO feature_status(segment_id,revision,status) VALUES(1,0,'running')")
        with self.assertRaisesRegex(ValueError, '特征提取'):
            web.restore(b'')

    def test_queue_reordering_is_persistent_and_preserves_feature_slots(self):
        work = queue.Queue()
        with web.connect() as db:
            ids = [db.execute("INSERT INTO videos(path,status,size,mtime,updated,queue_order) VALUES(?,'queued',1,1,1,?)", (str(i), i)).lastrowid for i in range(3)]
        for item in [('scan', ids[0]), ('feature', (4, 1)), ('scan', ids[1]), ('scan', ids[2])]:
            work.put(item)
        with patch.object(web, 'WORK', work):
            web.reorder_scan(ids[2], 'up')
            self.assertEqual(list(work.queue), [('scan', ids[0]), ('feature', (4, 1)), ('scan', ids[2]), ('scan', ids[1])])
            with web.connect() as db:
                ordered = [r[0] for r in db.execute('SELECT id FROM videos ORDER BY queue_order')]
            self.assertEqual(ordered, [ids[0], ids[2], ids[1]])
            with self.assertRaises(ValueError):
                web.reorder_scan(ids[0], 'up')

    def test_webdav_list_is_confined_to_configured_directory(self):
        web.private_json(web.config_file(), {'webdav_url': 'https://example.invalid/dav/'})
        xml = b'''<d:multistatus xmlns:d="DAV:">
          <d:response><d:href>/dav/asmr-backup-20260102-030405.zip</d:href></d:response>
          <d:response><d:href>/dav/sub/asmr-backup-20260102-030405.zip</d:href></d:response>
          <d:response><d:href>https://other.invalid/dav/asmr-backup-20260102-030405.zip</d:href></d:response>
          <d:response><d:href>/dav/%2e%2e/asmr-backup-20260102-030405.zip</d:href></d:response>
        </d:multistatus>'''
        with patch.object(web, 'webdav_request', return_value=xml):
            self.assertEqual(web.list_webdav(), ['asmr-backup-20260102-030405.zip'])
        with patch.object(web, 'webdav_request', return_value=b'<!DOCTYPE x [<!ENTITY x "test">]><x/>'):
            with self.assertRaises(ValueError):
                web.list_webdav()
        with self.assertRaises(ValueError):
            web.webdav_request('GET', '../review.db')

    def test_optional_candidates_do_not_require_start_and_remain_unconfirmed(self):
        from src import asmr_detector
        config = {'audio_start_mode': 'stereo_balance', 'ocr': {'enabled': True, 'strong_keywords': ['example']}}
        with patch.object(web, 'scan_progress'), patch.object(web, 'ffmpeg', return_value='ffmpeg'), patch.object(asmr_detector, 'detect_duozhi_start', return_value=200), patch.object(asmr_detector, 'detect_end', return_value=500) as end:
            candidates, notices = web.optional_candidates(1, self.root / 'video.mkv', config, 1000, 1000)
            self.assertEqual([c[2] for c in candidates], ['ocr_end'])
            self.assertEqual(end.call_args.args[1], 0)
            self.assertEqual(end.call_args.kwargs, {'search_offset': 0, 'coarse_step': 60})
            self.assertTrue(notices)
            from src.asmr_web_emby import chapter_candidates
            rows = [{'id': i, 'start': c[0], 'label': '', 'review': 'pending', 'suggestion': json.dumps({'notice': c[3]})} for i, c in enumerate(candidates)]
            self.assertEqual(chapter_candidates(rows, 2, 1000)['chapters'], [])

    def test_ocr_validates_duration_and_passes_coarse_step(self):
        from src import asmr_detector
        from src.asmr_web_emby import chapter_candidates
        config = {'ocr': {'enabled': True, 'strong_keywords': ['example'], 'coarse_step': 120}}
        with patch.object(web, 'ffmpeg', return_value='ffmpeg'), patch.object(asmr_detector, 'detect_end', return_value=500) as end:
            candidates, notices = web.optional_candidates(1, self.root / 'video.mkv', config, None, 1000)
            self.assertFalse(candidates)
            self.assertTrue(notices)
            end.assert_not_called()
            candidates, _ = web.optional_candidates(1, self.root / 'video.mkv', config, 1000, 1000)
            self.assertEqual(end.call_args.kwargs['coarse_step'], 120)
            rows = [{'id': 1, 'start': 500, 'label': '', 'review': 'pending', 'suggestion': json.dumps({'notice': candidates[0][3]})}]
            self.assertEqual(chapter_candidates(rows, 2, 1000)['chapters'], [])

    def test_ocr_progress_counts_frames_and_clears_on_cancel(self):
        from src import asmr_detector
        def detect(extractor, *args, **kwargs):
            self.assertEqual(web.OCR_PROGRESS[1], 0)
            extractor.get_frame(0)
            self.assertEqual(web.OCR_PROGRESS[1], 1)
            raise web.ScanCancelled()
        config = {'ocr': {'enabled': True, 'strong_keywords': ['example']}}
        with patch.object(web, 'scan_progress'), patch.object(web, 'ffmpeg', return_value='ffmpeg'), patch.object(asmr_detector, 'detect_end', side_effect=detect), patch.object(asmr_detector.FrameExtractor, 'get_frame', return_value=None):
            with self.assertRaises(web.ScanCancelled):
                web.optional_candidates(1, self.root / 'video.mkv', config, 1000, 1000)
        self.assertNotIn(1, web.OCR_PROGRESS)

    def test_webdav_download_limits_and_uses_configured_origin(self):
        from types import SimpleNamespace
        web.private_json(web.config_file(), {'webdav_url': 'https://example.invalid/dav', 'webdav_user': 'user'})
        web.private_json(web.secret_file(), {'webdav_password': 'test-password'})
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def read(self, limit): return b'x' * limit
        opener = SimpleNamespace(open=lambda request, timeout: Response())
        with patch.object(web.urllib.request, 'build_opener', return_value=opener) as build:
            with self.assertRaisesRegex(ValueError, '过大'):
                web.webdav_request('GET', 'asmr-backup-20260102-030405.zip')
            self.assertIsInstance(build.call_args.args[0], web.NoRedirect)

    def test_service_log_does_not_expose_exception_text(self):
        import logging
        handler = web.WebLogHandler()
        web.SERVICE_LOGS.clear()
        try:
            raise ValueError('sensitive value')
        except ValueError:
            record = logging.LogRecord('third-party', logging.ERROR, '/path/private.py', 1, 'sensitive value', (), __import__('sys').exc_info())
            handler.emit(record)
        self.assertNotIn('sensitive value', web.SERVICE_LOGS[-1]['message'])
        self.assertNotIn('/path/private.py', web.SERVICE_LOGS[-1]['message'])
        self.assertIn('ValueError', web.SERVICE_LOGS[-1]['message'])

    def test_http_log_levels_exclude_urls(self):
        import logging
        handler = object.__new__(web.Handler)
        with self.assertLogs(level='DEBUG') as captured:
            handler.log_message('%s %s %s', 'GET /private?token=secret', '200', '-')
            handler.log_message('%s %s %s', 'GET /private', '404', '-')
            handler.log_message('%s %s %s', 'GET /private', '500', '-')
        self.assertEqual([r.levelno for r in captured.records], [logging.DEBUG, logging.WARNING, logging.ERROR])
        self.assertEqual([r.getMessage() for r in captured.records], ['HTTP 200', 'HTTP 404', 'HTTP 500'])

    def test_ocr_candidate_uses_real_ffmpeg_frames(self):
        import imageio_ffmpeg
        from src import asmr_detector
        executable = imageio_ffmpeg.get_ffmpeg_exe()
        video = self.root / 'sample.mkv'
        subprocess.run([executable, '-v', 'error', '-f', 'lavfi', '-i', 'color=white:s=64x64:r=1:d=20', '-c:v', 'mpeg4', '-y', str(video)], check=True)
        class FakeOCR:
            def read(self, frame):
                return 'example ending'
        config = {'ocr': {'enabled': True, 'strong_keywords': ['example ending'], 'dark_screen': False}}
        with patch.object(web, 'scan_progress'), patch.object(web, 'ffmpeg', return_value=executable), patch.object(asmr_detector, 'OcrEngine', FakeOCR):
            candidates, notices = web.optional_candidates(1, video, config, 20, 20)
        self.assertFalse(notices)
        self.assertEqual(candidates[0][2], 'ocr_end')

    def test_ocr_fallback_searches_from_beginning_of_long_recording(self):
        from src import asmr_detector
        probes = []
        def is_end(ocr, extractor, seconds):
            probes.append(seconds)
            matched = 60 <= seconds < 180
            return matched, ['end'] if matched else [], ''
        config = {'ocr': {'enabled': True, 'strong_keywords': ['example']}}
        with patch.object(web, 'scan_progress'), patch.object(web, 'ffmpeg', return_value='ffmpeg'), patch.object(asmr_detector, 'OcrEngine'), patch.object(asmr_detector, '_ocr_is_end_frame', side_effect=is_end):
            candidates, notices = web.optional_candidates(1, self.root / 'video.mkv', config, 10000, 10000)
        self.assertEqual(candidates[0][0], 60)
        self.assertFalse(notices)
        self.assertIn(0, probes)
        self.assertTrue(any(t > 9000 for t in probes))

    def test_media_files_in_subdirectories_excludes_external_symlinks(self):
        folder = self.root / 'recordings'; folder.mkdir()
        nested = folder / 'sub'; nested.mkdir()
        (nested / 'audio.flac').write_bytes(b'audio')
        outside = self.root / 'outside.flac'; outside.write_bytes(b'audio')
        (nested / 'link.flac').symlink_to(outside)
        (folder / 'outside-dir').symlink_to(self.root, target_is_directory=True)
        (folder / 'top.flac').write_bytes(b'audio')
        self.assertEqual(web.media_files(folder), ['top.flac'])
        self.assertEqual(web.media_files(folder, True), ['top.flac', 'sub/audio.flac'])

    def test_backup_restore_preserves_snapshot(self):
        web.private_json(web.config_file(), {'scan_subdirectories': True})
        with web.connect() as db:
            db.execute("INSERT INTO profiles(platform,name) VALUES('example','one')")
        backup = web.backup_bytes()
        with zipfile.ZipFile(io.BytesIO(backup)) as archive:
            self.assertIn('settings.json', archive.namelist())
            self.assertNotIn('secrets.json', archive.namelist())
        with web.connect() as db:
            db.execute("INSERT INTO profiles(platform,name) VALUES('example','two')")
        web.restore(backup)
        with web.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM profiles').fetchone()[0], 1)
            self.assertTrue(web.settings(db)['scan_subdirectories'])
        self.assertTrue((web.DATA / 'before-restore.db').exists())
        invalid = io.BytesIO()
        with zipfile.ZipFile(invalid, 'w') as archive:
            archive.writestr('../bad', 'data')
        with self.assertRaises(ValueError):
            web.restore(invalid.getvalue())

    def test_real_audio_scan_and_incremental_feature(self):
        import imageio_ffmpeg
        executable = imageio_ffmpeg.get_ffmpeg_exe()
        folder = self.root / 'recordings'; folder.mkdir()
        audio = folder / '[2026][example][person]recording.flac'
        subprocess.run([executable, '-v', 'error', '-f', 'lavfi', '-i',
                        'sine=frequency=1000:duration=3', '-f', 'lavfi', '-i',
                        'sine=frequency=3000:duration=3', '-filter_complex',
                        '[0:a][1:a]concat=n=2:v=0:a=1', '-y', str(audio)], check=True)
        os.utime(audio, (time.time()-300, time.time()-300))
        with web.connect() as db:
            db.execute("INSERT INTO settings VALUES('watch_dir',?)", (str(folder),))
        with patch.object(web.WORK, 'put'), patch.object(web, 'ffmpeg', return_value=executable):
            video_id = web.enqueue(audio)
            web.scan_job(video_id)
            with web.connect() as db:
                segment = db.execute("INSERT INTO segments(video_id,start,end,kind,review,label,source) VALUES(?,0,6,'manual','missed','tap','manual')", (video_id,)).lastrowid
                short = db.execute("INSERT INTO segments(video_id,start,end,kind,review,label,source) VALUES(?,2,3,'manual','missed','tap','manual')", (video_id,)).lastrowid
            web.feature_job(segment)
            web.feature_job(short)
        with web.connect() as db:
            result = db.execute('SELECT features FROM segments WHERE id=?', (segment,)).fetchone()[0]
            features = json.loads(result)
            self.assertEqual(features['version'], 2)
            self.assertEqual([w['offset'] for w in features['windows']], [0, 2, 4])
            self.assertLess(features['windows'][0]['features'][4], 1500)
            self.assertGreater(features['windows'][-1]['features'][4], 2500)
            expanded = json.loads(db.execute('SELECT features FROM segments WHERE id=?', (short,)).fetchone()[0])['windows']
            self.assertEqual((expanded[0]['offset'], expanded[0]['duration'], expanded[0]['context']), (0, 1, False))
            self.assertEqual([w['offset'] for w in expanded[1:]], [-2, 1])
            self.assertTrue(all(w['context'] for w in expanded[1:]))
            self.assertEqual(db.execute('SELECT status FROM videos WHERE id=?', (video_id,)).fetchone()[0], 'done')

    def test_long_annotations_sample_across_full_range(self):
        import numpy as np
        from types import SimpleNamespace
        folder = self.root / 'recordings'; folder.mkdir()
        audio = folder / 'recording.flac'; audio.write_bytes(b'fake')
        with web.connect() as db:
            db.execute("INSERT INTO settings VALUES('watch_dir',?)", (str(folder),))
            video = db.execute("INSERT INTO videos(path,status,size,mtime,updated) VALUES(?,'done',1,1,1)", (str(audio),)).lastrowid
            segment = db.execute("INSERT INTO segments(video_id,start,end,kind,review) VALUES(?,10,1210,'manual','missed')", (video,)).lastrowid
        pcm = np.zeros((32000, 2), dtype='<i2').tobytes()
        with patch.object(web, 'ffmpeg', return_value='ffmpeg'), patch.object(web.subprocess, 'run', return_value=SimpleNamespace(stdout=pcm)) as run:
            web.feature_job(segment)
        self.assertEqual(run.call_count, web.MAX_FEATURE_WINDOWS)
        with web.connect() as db:
            result = json.loads(db.execute('SELECT features FROM segments WHERE id=?', (segment,)).fetchone()[0])
        self.assertEqual(result['windows'][0]['offset'], 0)
        self.assertEqual(result['windows'][-1]['offset'], 1198)
        self.assertEqual(len(result['windows']), web.MAX_FEATURE_WINDOWS)

    def test_legacy_single_vector_reference_remains_usable(self):
        import numpy as np
        from src import asmr_report
        folder = self.root / 'recordings'; folder.mkdir()
        audio = folder / '[2026][example][person]recording.flac'; audio.write_bytes(b'fake')
        os.utime(audio, (time.time()-300, time.time()-300))
        with web.connect() as db:
            db.execute("INSERT INTO settings VALUES('watch_dir',?)", (str(folder),))
        with patch.object(web.WORK, 'put'):
            video = web.enqueue(audio)
        values = [-20, 2, 1, .1, 1000, .1, .1, 0]
        with web.connect() as db:
            profile = db.execute("INSERT INTO profiles(platform,name) VALUES('test','one')").lastrowid
            db.execute('UPDATE videos SET profile_id=? WHERE id=?', (profile, video))
            other = db.execute("INSERT INTO videos(path,profile_id,size,mtime,updated) VALUES('other',?,0,0,1)", (profile,)).lastrowid
            db.execute("INSERT INTO segments(video_id,start,end,kind,review,label,features) VALUES(?,0,1,'manual','missed','test',?)", (other, json.dumps(values)))
        with patch.object(asmr_report, 'scan', return_value=(np.tile(values, (3, 1)), [(1, 2)])), patch.object(asmr_report, 'stereo_candidates', return_value=[]), patch.object(web, 'ffmpeg', return_value='ffmpeg'):
            web.scan_job(video)
        with web.connect() as db:
            suggestion = json.loads(db.execute("SELECT suggestion FROM segments WHERE kind='programme'").fetchone()[0])
        self.assertEqual(suggestion['nearest_label'], 'test')
        self.assertEqual(suggestion['distance'], 0)

    def test_ocr_end_historical_features_do_not_match(self):
        import numpy as np
        from src import asmr_report
        folder = self.root / 'recordings'; folder.mkdir()
        audio = folder / '[2026][example][person]recording.flac'; audio.write_bytes(b'fake')
        os.utime(audio, (time.time()-300, time.time()-300))
        with web.connect() as db:
            db.execute("INSERT INTO settings VALUES('watch_dir',?)", (str(folder),))
        with patch.object(web.WORK, 'put'):
            video = web.enqueue(audio)
        values = [-20, 2, 1, .1, 1000, .1, .1, 0]
        with web.connect() as db:
            profile = db.execute("INSERT INTO profiles(platform,name) VALUES('test','one')").lastrowid
            db.execute('UPDATE videos SET profile_id=? WHERE id=?', (profile, video))
            other = db.execute("INSERT INTO videos(path,profile_id,size,mtime,updated) VALUES('other',?,0,0,1)", (profile,)).lastrowid
            for review in ('correct', 'false_positive'):
                segment = db.execute("INSERT INTO segments(video_id,start,end,kind,review,label,features) VALUES(?,0,1,'ocr_end',?,'test',?)", (other, review, json.dumps(values))).lastrowid
                db.execute('INSERT INTO boundary_samples VALUES(?,?)', (segment, json.dumps([1]*24)))
        with patch.object(asmr_report, 'scan', return_value=(np.tile(values, (3, 1)), [])), patch.object(asmr_report, 'stereo_candidates', return_value=[]), patch.object(web, 'ffmpeg', return_value='ffmpeg'), patch('src.asmr_boundary.rank_candidates') as rank:
            web.scan_job(video)
            rank.assert_not_called()
        with web.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM segments WHERE video_id=? AND kind='programme'", (video,)).fetchone()[0], 0)

    def test_ocr_end_review_never_extracts_or_exposes_features(self):
        with web.connect() as db:
            profile = db.execute("INSERT INTO profiles(platform,name) VALUES('test','one')").lastrowid
            video = db.execute("INSERT INTO videos(path,profile_id,status,size,mtime,updated) VALUES('recording',?,'done',1,1,1)", (profile,)).lastrowid
            segment = db.execute("INSERT INTO segments(video_id,start,end,kind,features) VALUES(?,0,1,'ocr_end','historical')", (video,)).lastrowid
            db.execute("INSERT INTO feature_status(segment_id,revision,status) VALUES(?,0,'queued')", (segment,))
        server = web.ThreadingHTTPServer(('127.0.0.1', 0), web.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        base = f'http://127.0.0.1:{server.server_port}'
        set_password_for_test(server, "example-password-long")
        session_cookie = login_for_test(server)
        def request(path, data=None):
            body = None if data is None else json.dumps(data).encode()
            with urllib.request.urlopen(urllib.request.Request(base + path, data=body, headers={'Cookie': session_cookie, 'X-ASMR-Request': '1'})) as result:
                return json.load(result)
        self.assertEqual(request(f'/api/profile-samples?profile_id={profile}')['total'], 0)
        self.assertEqual(request('/api/state')['profiles'][0]['samples'], 0)
        with patch.object(web.WORK, 'put') as put:
            for review in ('correct', 'false_positive', 'uncertain', 'missed'):
                request('/api/segment', {'id': segment, 'start': 0, 'end': 1, 'review': review, 'label': 'test'})
            put.assert_not_called()
        with self.assertRaises(urllib.error.HTTPError):
            request('/api/profile-sample-reextract', {'id': segment, 'profile_id': profile, 'revision': 4})
        web.feature_job(segment, 0)
        with web.connect() as db:
            self.assertEqual(db.execute('SELECT features FROM segments WHERE id=?', (segment,)).fetchone()[0], 'historical')
            self.assertEqual(db.execute('SELECT status FROM feature_status WHERE segment_id=?', (segment,)).fetchone()[0], 'superseded')

    def test_confirmed_boundary_extracts_context(self):
        import imageio_ffmpeg
        executable = imageio_ffmpeg.get_ffmpeg_exe()
        folder = self.root / 'recordings'; folder.mkdir()
        audio = folder / 'recording.flac'
        subprocess.run([executable, '-v', 'error', '-f', 'lavfi', '-i',
                        'sine=frequency=1000:duration=130', '-y', str(audio)], check=True)
        with web.connect() as db:
            db.execute("INSERT INTO settings VALUES('watch_dir',?)", (str(folder),))
            video = db.execute("INSERT INTO videos(path,status,size,mtime,updated) VALUES(?,'done',1,1,1)", (str(audio),)).lastrowid
            segment = db.execute("INSERT INTO segments(video_id,start,end,kind,review,label) VALUES(?,65,66,'manual','missed','ASMR正式开始')", (video,)).lastrowid
        with patch.object(web, 'ffmpeg', return_value=executable):
            web.feature_job(segment)
            evidence = web.segment_evidence(audio, 65)
        with web.connect() as db:
            result = db.execute('SELECT vector FROM boundary_samples WHERE segment_id=?', (segment,)).fetchone()
        self.assertIsNotNone(result)
        self.assertEqual(len(json.loads(result[0])), 24)
        self.assertAlmostEqual(evidence['level_db']['delta'], 0, places=1)
        self.assertEqual(len(evidence['timeline']), 120)
        self.assertEqual((evidence['timeline'][0]['offset'], evidence['timeline'][-1]['offset']), (-60, 59))
        self.assertEqual(len(evidence['timeline'][0]['features']), 8)
        self.assertAlmostEqual(evidence['timeline'][0]['features'][0], evidence['level_db']['before'], places=1)

    def test_boundary_training_excludes_same_video(self):
        import numpy as np
        from src import asmr_report, asmr_boundary
        folder = self.root / 'recordings'; folder.mkdir()
        first = folder / '[2026-01][example][person]one.flac'
        second = folder / '[2026-02][example][person]two.flac'
        for path in (first, second):
            path.write_bytes(b'fake')
            os.utime(path, (time.time()-300, time.time()-300))
        with web.connect() as db:
            db.execute("INSERT INTO settings VALUES('watch_dir',?)", (str(folder),))
        with patch.object(web.WORK, 'put'):
            one, two = web.enqueue(first), web.enqueue(second)
        with web.connect() as db:
            segment = db.execute("INSERT INTO segments(video_id,start,end,kind,review,label) VALUES(?,70,71,'manual','missed','ASMR正式开始')", (one,)).lastrowid
            db.execute('INSERT INTO boundary_samples VALUES(?,?)', (segment, json.dumps([1]*24)))
        f = np.tile([-20, 2, 1, .1, 1000, .1, .1, 0], (200, 1))
        with (patch.object(asmr_report, 'scan', return_value=(f, [])),
              patch.object(asmr_report, 'stereo_candidates', return_value=[]),
              patch.object(asmr_boundary, 'rank_candidates', return_value=[{'seconds':80,'distance':1,'example_count':1}]) as rank,
              patch.object(web, 'ffmpeg', return_value='ffmpeg')):
            web.scan_job(one)
            rank.assert_not_called()
            web.scan_job(two)
            rank.assert_called_once()
        with web.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM segments WHERE video_id=? AND kind='start_boundary'", (two,)).fetchone()[0], 1)

    def test_scan_ocr_independent_of_audio_boundary(self):
        import numpy as np
        from src import asmr_report, asmr_boundary, asmr_detector
        folder = self.root / 'recordings'; folder.mkdir()
        first = folder / '[2026-01][example][person]one.mkv'
        second = folder / '[2026-02][example][person]two.mkv'
        for path in (first, second):
            path.write_bytes(b'fake')
            os.utime(path, (time.time()-300, time.time()-300))
        with web.connect() as db:
            db.execute("INSERT INTO settings VALUES('watch_dir',?)", (str(folder),))
        with patch.object(web.WORK, 'put'):
            one, two = web.enqueue(first), web.enqueue(second)
        with web.connect() as db:
            db.execute("UPDATE profiles SET config=?", (json.dumps({'ocr': {'enabled': True, 'strong_keywords': ['example']}}),))
            segment = db.execute("INSERT INTO segments(video_id,start,end,kind,review,label) VALUES(?,70,71,'manual','missed','ASMR正式开始')", (one,)).lastrowid
            db.execute('INSERT INTO boundary_samples VALUES(?,?)', (segment, json.dumps([1]*24)))
        features = np.tile([-20, 2, 1, .1, 1000, .1, .1, 0], (200, 1))
        with (patch.object(asmr_report, 'scan', return_value=(features, [])),
              patch.object(asmr_boundary, 'rank_candidates', return_value=[{'seconds': 80, 'distance': 1, 'example_count': 1}, {'seconds': 100, 'distance': 3, 'example_count': 1}]),
              patch.object(asmr_detector.FrameExtractor, 'probe_duration', return_value=1000),
              patch.object(asmr_detector, 'detect_end', return_value=500) as end,
              patch.object(web, 'ffmpeg', return_value='ffmpeg')):
            web.scan_job(two)
        self.assertEqual(end.call_args.args[1], 0)
        self.assertEqual(end.call_args.kwargs['search_offset'], 0)
        with web.connect() as db:
            rows = db.execute("SELECT kind, review, suggestion FROM segments WHERE video_id=? ORDER BY kind", (two,)).fetchall()
        self.assertEqual([row['kind'] for row in rows], ['ocr_end', 'start_boundary'])
        self.assertTrue(all(row['review'] == 'pending' for row in rows))
        self.assertIn('需人工复核', json.loads(rows[0]['suggestion'])['notice'])

    def test_login_page_session_flow_and_basic_auth_retired(self):
        server = web.ThreadingHTTPServer(('127.0.0.1', 0), web.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        base = f'http://127.0.0.1:{server.server_port}'

        status, headers, _ = request_without_redirect(base + '/')
        self.assertEqual((status, headers['Location']), (303, '/init'))
        status, headers, _ = request_without_redirect(base + '/api/state')
        self.assertEqual(status, 401)
        self.assertIsNone(headers.get('WWW-Authenticate'))
        status, _, body = request_without_redirect(base + '/init')
        self.assertEqual(status, 200)
        self.assertIn('首次设置'.encode(), body)

        status, headers, _ = request_without_redirect(
            base + '/init', b'password=first-password&password_confirm=other')
        self.assertEqual(status, 303)
        self.assertIn('/init?error=', headers['Location'])
        status, headers, _ = request_without_redirect(
            base + '/init', b'password=first-password&password_confirm=first-password')
        self.assertEqual(status, 303)
        self.assertIn('/login?msg=', headers['Location'])

        # 初始化入口只能使用一次，不能匿名改密码。
        status, headers, _ = request_without_redirect(
            base + '/init', b'password=hacked-password&password_confirm=hacked-password')
        self.assertEqual((status, headers['Location']), (303, '/login'))
        status, headers, body = request_without_redirect(base + '/init')
        self.assertEqual((status, headers['Location']), (303, '/'))
        self.assertNotIn('首次设置'.encode(), body)

        status, headers, _ = request_without_redirect(
            base + '/login', b'username=admin&password=hacked-password')
        self.assertEqual(status, 303)
        self.assertIn('/login?error=', headers['Location'])
        status, headers, _ = request_without_redirect(
            base + '/login', b'username=other&password=first-password')
        self.assertIn('/login?error=', headers['Location'])

        status, headers, _ = request_without_redirect(
            base + '/login', b'username=admin&password=first-password')
        self.assertEqual((status, headers['Location']), (303, '/'))
        cookie_header = headers['Set-Cookie']
        self.assertIn('auth_session=', cookie_header)
        self.assertIn('HttpOnly', cookie_header)
        self.assertIn('SameSite=Lax', cookie_header)
        cookie = cookie_header.split(';', 1)[0]

        status, _, body = request_without_redirect(base + '/', headers={'Cookie': cookie})
        self.assertEqual(status, 200)
        self.assertIn('退出登录'.encode(), body)

        # 旧版 Basic Auth 头不再被接受。
        basic = 'Basic ' + __import__('base64').b64encode(b'admin:first-password').decode()
        status, headers, _ = request_without_redirect(
            base + '/api/state', headers={'Authorization': basic})
        self.assertEqual(status, 401)
        self.assertIsNone(headers.get('WWW-Authenticate'))
        status, headers, _ = request_without_redirect(base + '/', headers={'Authorization': basic})
        self.assertEqual((status, headers['Location']), (303, '/login'))

        # 备份不含会话，恢复也会清除会话。
        with zipfile.ZipFile(io.BytesIO(web.backup_bytes())) as archive:
            snapshot = self.root / 'backup-sessions.db'
            snapshot.write_bytes(archive.read('review.db'))
        with sqlite3.connect(snapshot) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM web_sessions').fetchone()[0], 0)

        status, headers, _ = request_without_redirect(base + '/logout', headers={'Cookie': cookie})
        self.assertEqual((status, headers['Location']), (303, '/login'))
        self.assertIn('Max-Age=0', headers['Set-Cookie'])
        status, _, _ = request_without_redirect(base + '/api/state', headers={'Cookie': cookie})
        self.assertEqual(status, 401)

    def test_http_auth_csrf_and_settings(self):
        server = web.ThreadingHTTPServer(('127.0.0.1', 0), web.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        base = f'http://127.0.0.1:{server.server_port}'
        
        # 首先设置密码
        set_password_for_test(server, "test123456")
        
        # 测试 1: 无认证访问 API 应返回 401
        with self.assertRaises(urllib.error.HTTPError) as failure:
            urllib.request.urlopen(base + '/api/state')
        self.assertEqual(failure.exception.code, 401)
        
        # 测试 2: 使用会话认证
        session_cookie = login_for_test(server, "admin", "test123456")
        
        # 测试 3: 带会话的 API 调用应成功
        payload = json.dumps({'watch_dir': str(self.root), 'mode':'manual', 'schedule':'03:00'}).encode()
        req = urllib.request.Request(base + '/api/settings', data=payload, headers={'Cookie': session_cookie, 'X-ASMR-Request': '1'}, method='POST')
        with urllib.request.urlopen(req) as result:
            self.assertTrue(json.load(result)['ok'])
        
        # 测试 4: 获取状态应成功
        req = urllib.request.Request(base + '/api/state', headers={'Cookie': session_cookie})
        with urllib.request.urlopen(req) as result:
            config = json.load(result)['settings']
            self.assertEqual(config['watch_dir'], str(self.root))
            self.assertFalse(config['scan_subdirectories'])
        
        # 测试 5: 更新设置
        req = urllib.request.Request(base + '/api/settings', data=json.dumps({'emby_threshold': 3, 'review_threshold': 2.5, 'merge_gap': 120}).encode(), headers={'Cookie': session_cookie, 'X-ASMR-Request': '1'}, method='POST')
        with urllib.request.urlopen(req) as result:
            self.assertTrue(json.load(result)['ok'])
        with web.connect() as db:
            config = web.settings(db)
            self.assertEqual((config['watch_dir'], config['mode'], config['emby_threshold']), (str(self.root), 'manual', 3))
            self.assertEqual((config['review_threshold'], config['merge_gap']), (2.5, 120))
        
        # 测试 6: 无效设置应返回 400
        req = urllib.request.Request(base + '/api/settings', data=json.dumps({'merge_gap': 3601}).encode(), headers={'Cookie': session_cookie, 'X-ASMR-Request': '1'}, method='POST')
        with self.assertRaises(urllib.error.HTTPError) as failure:
            urllib.request.urlopen(req)
        self.assertEqual(failure.exception.code, 400)
        
        # 测试 7: 设置凭据
        payload = json.dumps({'watch_dir': str(self.root), 'mode':'manual', 'schedule':'03:00',
                              'webdav_url':'https://example.invalid/dav', 'webdav_user':'test',
                              'webdav_password':'sample-credential', 'emby_token':'sample-token', 'scan_subdirectories': True}).encode()
        req = urllib.request.Request(base + '/api/settings', data=payload, headers={'Cookie': session_cookie, 'X-ASMR-Request': '1'}, method='POST')
        with urllib.request.urlopen(req) as result:
            self.assertTrue(json.load(result)['ok'])
        self.assertEqual(web.secret_file().stat().st_mode & 0o777, 0o600)
        
        # 测试 8: 凭据不应暴露
        req = urllib.request.Request(base + '/api/state', headers={'Cookie': session_cookie})
        with urllib.request.urlopen(req) as result:
            response = result.read()
            self.assertNotIn(b'sample-credential', response)
            self.assertNotIn(b'sample-token', response)
            self.assertTrue(json.loads(response)['secret_status']['webdav_password'])
        with zipfile.ZipFile(io.BytesIO(web.backup_bytes())) as archive:
            self.assertNotIn(b'sample-credential', archive.read('settings.json'))
            self.assertNotIn(b'sample-token', archive.read('settings.json'))
            self.assertTrue(json.loads(archive.read('settings.json'))['scan_subdirectories'])
        
        # 测试 9: 文件列表
        nested = self.root / 'sub'; nested.mkdir()
        audio = nested / 'sample.flac'; audio.write_bytes(b'data')
        os.utime(audio, (time.time()-300, time.time()-300))
        req = urllib.request.Request(base + '/api/files', headers={'Cookie': session_cookie})
        with urllib.request.urlopen(req) as result:
            self.assertIn('sub/sample.flac', json.load(result))
        
        # 测试 10: 任务提交
        headers = {'Cookie': session_cookie, 'X-ASMR-Request': '1'}
        with patch.object(web.WORK, 'put'):
            req = urllib.request.Request(base + '/api/scan', data=json.dumps({'file':'sub/sample.flac'}).encode(), headers=headers, method='POST')
            with urllib.request.urlopen(req) as result:
                self.assertIn('id', json.load(result))
        req = urllib.request.Request(base + '/api/scan', data=json.dumps({'file':'../sample.flac'}).encode(), headers=headers, method='POST')
        with self.assertRaises(urllib.error.HTTPError) as failure:
            urllib.request.urlopen(req)
        self.assertEqual(failure.exception.code, 400)

    def test_segment_pagination_filtering_and_video_counts(self):
        with web.connect() as db:
            video = db.execute("INSERT INTO videos(path,status,size,mtime,updated) VALUES('recording.flac','done',1,1,1)").lastrowid
            other = db.execute("INSERT INTO videos(path,status,size,mtime,updated) VALUES('other.flac','done',1,1,2)").lastrowid
            db.executemany("INSERT INTO segments(video_id,start,end,kind,review) VALUES(?,?,?,'impact',?)",
                           [(video, i, i + 1, 'pending' if i < 105 else 'correct') for i in range(108)] + [(other, 0, 1, 'pending')])
        server = web.ThreadingHTTPServer(('127.0.0.1', 0), web.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        base = f'http://127.0.0.1:{server.server_port}'
        set_password_for_test(server, "example-password-long")
        session_cookie = login_for_test(server)
        def get(path):
            with urllib.request.urlopen(urllib.request.Request(base + path, headers={'Cookie': session_cookie})) as result:
                return json.load(result)
        videos = get('/api/state')['videos']
        self.assertEqual(next(v for v in videos if v['id'] == video)['pending_count'], 105)
        self.assertEqual(next(v for v in videos if v['id'] == video)['reviewed_count'], 3)
        first = get(f'/api/segments?video_id={video}&status=pending&page=0')
        second = get(f'/api/segments?video_id={video}&status=pending&page=1')
        self.assertEqual((first['total'], len(first['segments']), len(second['segments'])), (105, 100, 5))
        self.assertEqual([s['start'] for s in second['segments']], list(range(100, 105)))
        reviewed = get(f'/api/segments?video_id={video}&status=reviewed&page=0')
        self.assertEqual((reviewed['total'], len(reviewed['segments'])), (3, 3))
        self.assertEqual(get(f'/api/segments?video_id={video}&status=all')['total'], 108)
        timeline = get(f'/api/timeline?video_id={video}')
        self.assertEqual((timeline['total'], len(timeline['segments']), timeline['truncated']), (108, 108, False))
        self.assertEqual({s['review'] for s in timeline['segments']}, {'pending', 'correct'})
        self.assertTrue(all(s['video_id'] == video for s in timeline['segments']))
        exported = get(f'/api/annotations-export?video_id={video}')
        self.assertEqual((exported['format'], len(exported['segments'])), (1, 108))
        self.assertNotIn('path', exported['segments'][0])
        with self.assertRaises(urllib.error.HTTPError):
            get(f'/api/segments?video_id={video}&status=invalid')
        with self.assertRaises(urllib.error.HTTPError):
            get('/api/timeline?video_id=999999')

    def test_profile_samples_delete_and_stale_feature_job(self):
        from types import SimpleNamespace
        folder = self.root / 'recordings'; folder.mkdir()
        audio = folder / 'recording.flac'; audio.write_bytes(b'audio')
        with web.connect() as db:
            db.execute("INSERT INTO settings VALUES('watch_dir',?)", (str(folder),))
            profile = db.execute("INSERT INTO profiles(platform,name) VALUES('test','one')").lastrowid
            other = db.execute("INSERT INTO profiles(platform,name) VALUES('test','two')").lastrowid
            video = db.execute("INSERT INTO videos(path,profile_id,status,size,mtime,updated) VALUES(?,?,'done',1,1,1)", (str(audio), profile)).lastrowid
            segment = db.execute("INSERT INTO segments(video_id,start,end,kind,review,label,note,features) VALUES(?,0,1,'manual','correct','tap','keep',?)", (video, json.dumps([1]*8))).lastrowid
            db.execute("INSERT INTO boundary_samples VALUES(?,?)", (segment, json.dumps([1]*24)))
        server = web.ThreadingHTTPServer(('127.0.0.1', 0), web.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        base = f'http://127.0.0.1:{server.server_port}'
        set_password_for_test(server, "example-password-long")
        session_cookie = login_for_test(server)
        def request(path, data=None):
            body = None if data is None else json.dumps(data).encode()
            headers = {'Cookie': session_cookie, 'X-ASMR-Request': '1'}
            with urllib.request.urlopen(urllib.request.Request(base + path, data=body, headers=headers)) as result:
                return json.load(result)
        samples = request(f'/api/profile-samples?profile_id={profile}')
        self.assertEqual(samples['total'], 1)
        self.assertEqual(json.loads(samples['samples'][0]['boundary']), [1]*24)
        self.assertEqual(request(f'/api/profile-samples?profile_id={other}')['total'], 0)
        with self.assertRaises(urllib.error.HTTPError):
            request('/api/profile-sample-delete', {'id': segment, 'profile_id': other, 'revision': 0})

        started, resume = threading.Event(), threading.Event()
        def decode(*args, **kwargs):
            started.set()
            if not resume.wait(5):
                raise TimeoutError('feature job did not resume')
            return SimpleNamespace(stdout=b'\0' * 64000)
        with patch.object(web, 'ffmpeg', return_value='ffmpeg'), patch('src.asmr_detector.FrameExtractor.probe_duration', return_value=30), patch.object(web.subprocess, 'run', side_effect=decode):
            job = threading.Thread(target=web.feature_job, args=(segment, 0)); job.start()
            self.assertTrue(started.wait(5))
            try:
                request('/api/profile-sample-delete', {'id': segment, 'profile_id': profile, 'revision': 0})
            finally:
                resume.set(); job.join(10)
            self.assertFalse(job.is_alive())
        with web.connect() as db:
            row = db.execute('SELECT * FROM segments WHERE id=?', (segment,)).fetchone()
            self.assertIsNone(row['features'])
            self.assertEqual((row['feature_revision'], row['review'], row['label'], row['note']), (1, 'correct', 'tap', 'keep'))
            self.assertIsNone(db.execute('SELECT * FROM boundary_samples WHERE segment_id=?', (segment,)).fetchone())
        with self.assertRaises(urllib.error.HTTPError):
            request('/api/profile-sample-delete', {'id': segment, 'profile_id': profile, 'revision': 0})
        self.assertEqual(request(f'/api/profile-samples?profile_id={profile}')['total'], 0)
        self.assertTrue(audio.exists())

    def test_migrate_legacy_schema(self):
        with sqlite3.connect(':memory:') as db:
            db.execute('CREATE TABLE segments(id INTEGER PRIMARY KEY)')
            web.migrate_schema(db)
            self.assertIn('feature_revision', [row[1] for row in db.execute('PRAGMA table_info(segments)')])

    def test_batch_review_and_undo_preserve_individual_edits(self):
        with web.connect() as db:
            video = db.execute("INSERT INTO videos(path,size,mtime,updated) VALUES('one',1,1,1)").lastrowid
            other = db.execute("INSERT INTO videos(path,size,mtime,updated) VALUES('two',1,1,1)").lastrowid
            db.executemany("INSERT INTO segments(video_id,start,end,kind,review) VALUES(?,0,1,'impact',?)", [(video, 'pending')] * 105 + [(video, 'correct'), (other, 'pending')])
        server = web.ThreadingHTTPServer(('127.0.0.1', 0), web.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        base = f'http://127.0.0.1:{server.server_port}'
        set_password_for_test(server, "example-password-long")
        session_cookie = login_for_test(server)
        def post(path, data):
            request = urllib.request.Request(base + path, data=json.dumps(data).encode(), headers={'Cookie': session_cookie, 'X-ASMR-Request': '1'})
            with urllib.request.urlopen(request) as result:
                return json.load(result)
        with self.assertRaises(urllib.error.HTTPError):
            post('/api/review-batch', {'video_id': video, 'count': 104})
        with patch.object(web.WORK, 'put') as put:
            batch = post('/api/review-batch', {'video_id': video, 'count': 105})
            self.assertEqual(batch['count'], 105)
            put.assert_not_called()
            with web.connect() as db:
                segment = db.execute("SELECT id FROM segments WHERE review_batch=? LIMIT 1", (batch['batch'],)).fetchone()[0]
            post('/api/segment', {'id': segment, 'start': 0, 'end': 1, 'review': 'correct'})
            self.assertEqual(post('/api/review-batch-undo', {'video_id': video, 'batch': batch['batch']})['count'], 104)
        with web.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM segments WHERE video_id=? AND review='pending'", (video,)).fetchone()[0], 104)
            self.assertEqual(db.execute("SELECT count(*) FROM segments WHERE video_id=? AND review='correct'", (video,)).fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT count(*) FROM segments WHERE video_id=? AND review='pending'", (other,)).fetchone()[0], 1)

    def test_both_positive_and_negative_distances_are_visible(self):
        import numpy as np
        from src import asmr_report
        folder = self.root / 'recordings'; folder.mkdir()
        audio = folder / 'recording.flac'; audio.write_bytes(b'fake')
        os.utime(audio, (time.time()-300, time.time()-300))
        with web.connect() as db:
            db.execute("INSERT INTO settings VALUES('watch_dir',?)", (str(folder),))
            profile = db.execute("INSERT INTO profiles(platform,name) VALUES('test','one')").lastrowid
            stat = audio.stat()
            video = db.execute("INSERT INTO videos(path,profile_id,size,mtime,updated) VALUES(?,?,?,?,1)", (str(audio), profile, stat.st_size, stat.st_mtime)).lastrowid
            other = db.execute("INSERT INTO videos(path,profile_id,size,mtime,updated) VALUES('other',?,0,0,1)", (profile,)).lastrowid
            db.executemany("INSERT INTO segments(video_id,start,end,kind,review,label,features) VALUES(?,0,1,'manual',?,?,?)", [(other, 'correct', 'positive', json.dumps([0]*8)), (other, 'false_positive', 'positive', json.dumps([1]*8))])
        with patch.object(asmr_report, 'scan', return_value=(np.zeros((3, 8)), [(1, 2)])), patch.object(asmr_report, 'stereo_candidates', return_value=[]), patch.object(web, 'ffmpeg', return_value='ffmpeg'):
            web.scan_job(video)
        with web.connect() as db:
            suggestion = json.loads(db.execute("SELECT suggestion FROM segments WHERE kind='programme'").fetchone()[0])
        self.assertEqual(suggestion['matches']['positive']['label'], 'positive')
        self.assertEqual(suggestion['matches']['negative']['label'], 'positive')
        self.assertLess(suggestion['matches']['positive']['distance'], suggestion['matches']['negative']['distance'])


if __name__ == '__main__':
    unittest.main()
