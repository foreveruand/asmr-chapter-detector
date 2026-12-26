import os
import io
import json
import sqlite3
import tempfile
import unittest
import uuid
from contextlib import redirect_stdout
from unittest.mock import patch

try:
    import numpy as np
    from src import asmr_detector as detector
    from src import asmr_version
except ModuleNotFoundError as exc:
    if exc.name not in ("numpy", "cv2"):
        raise
    raise unittest.SkipTest("ASMR optional dependencies missing") from exc


class DetectorTests(unittest.TestCase):
    def test_audio_candidates_are_read_only(self):
        with tempfile.NamedTemporaryFile(suffix='.mkv') as video:
            output = io.StringIO()
            with (patch('src.asmr_audio.analyze_audio_candidates', return_value=[{'second': 42}]),
                  patch.object(detector.shutil, 'which', return_value='/usr/bin/ffmpeg'),
                  redirect_stdout(output)):
                self.assertEqual(detector.main([video.name, '--ffmpeg', 'ffmpeg', '--mode', 'audio']), 0)
            result = json.loads(next(line.removeprefix('ASMR_AUDIO_CANDIDATES=')
                                     for line in output.getvalue().splitlines()
                                     if line.startswith('ASMR_AUDIO_CANDIDATES=')))
            self.assertFalse(result['calibrated'])
            self.assertEqual(result['candidates'], [{'second': 42}])
            with self.assertRaises(SystemExit):
                detector.main([video.name, '--mode', 'audio', '--update-emby'])

    def test_refresh_failure_reports_committed_write(self):
        with tempfile.NamedTemporaryFile(suffix='.mkv') as video:
            output = io.StringIO()
            with (patch.object(detector, 'FrameExtractor') as extractor,
                  patch.object(detector, 'detect_start', return_value=10),
                  patch.object(detector, 'detect_end', return_value=80),
                  patch.object(detector, 'detect_audio_start', return_value=None),
                  patch.object(detector, 'update_emby_chapters', return_value=123),
                  patch.object(detector, 'query_chapters', return_value=[]),
                  patch.object(detector, 'refresh_emby_item', return_value=False),
                  patch.object(detector.shutil, 'which', return_value='/usr/bin/ffmpeg'),
                  redirect_stdout(output)):
                extractor.return_value.probe_duration.return_value = 100
                self.assertEqual(detector.main([video.name, '--ffmpeg', 'ffmpeg', '--update-emby',
                                                '--emby-url', 'http://localhost', '--emby-token', 'test']), 3)
            self.assertIn('ASMR_WRITTEN={"item_id": 123}', output.getvalue())

    def test_duozhi_stereo_transition_requires_sustained_change(self):
        imbalance = [10.0] * 80 + [1.0] * 12
        levels = [-30.0] * 80 + [-17.0] * 12
        self.assertEqual(detector.detect_duozhi_transition(imbalance, levels), 400)
        self.assertIsNone(detector.detect_duozhi_transition(imbalance, [-30.0] * 92))
        self.assertIsNone(detector.detect_duozhi_transition([1.0] * 92, levels))

    def test_duozhi_open_end_only_after_confirmed_audio_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            video = os.path.join(tmp, '[Example][Streamer]test.mkv')
            open(video, 'wb').close()
            out = io.StringIO()
            with (patch('src.asmr_profiles.load_profile', return_value={'audio_start_mode': 'stereo_balance'}),
                  patch.object(detector, 'FrameExtractor') as extractor,
                  patch.object(detector, 'detect_duozhi_start', return_value=415),
                  patch.object(detector, 'detect_end', side_effect=detector.EndNotFound('none')),
                  patch.object(detector.shutil, 'which', return_value='/usr/bin/ffmpeg'),
                  redirect_stdout(out)):
                extractor.return_value.probe_duration.return_value = 2000
                self.assertEqual(detector.main([video, '--ffmpeg', 'ffmpeg']), 0)
            result = json.loads(next(x[12:] for x in out.getvalue().splitlines() if x.startswith('ASMR_RESULT=')))
            self.assertEqual(result['start_sec'], 415)
            self.assertTrue(result['open_end'])
            self.assertEqual(result['chapters'], [[415, 'ASMR'], [715, 'ASMR'], [1015, 'ASMR']])

    def test_start_fallback_chapters_stop_at_ten_minutes_or_end(self):
        plan = detector.chapter_plan(100, 1000, 215, [])
        self.assertEqual([s for s, _ in plan], [100, 215, 400, 700, 1000])
        short = detector.chapter_plan(100, 280, None, [], open_end=True)
        self.assertEqual([s for s, _ in short], [100])

    def test_audio_candidate_requires_sustained_relative_drop(self):
        levels = [-18.0] * 40 + [-38.0] * 30
        self.assertEqual(detector.detect_audio_onset(levels, 100), 140)
        self.assertIsNone(detector.detect_audio_onset([-18.0] * 40 + [-80.0] * 30, 100))
        self.assertIsNone(detector.detect_audio_onset([-18.0] * 40 + [-38.0] * 4 + [-18.0] * 30, 100))

    def test_plan_deduplicates_candidate_and_omits_out_of_range_points(self):
        plan = detector.chapter_plan(100, 800, 400, [])
        self.assertEqual([s for s, _ in plan], [100, 400, 700, 800])
        self.assertEqual(plan[1][1], 'ASMR 正式开始（声音候选）')
        self.assertEqual(detector.chapter_plan(100, 400, 400, []),
                         [(100, 'ASMR'), (400, '结语 / 录播')])

    def test_main_detects_boundaries_with_audio_analysis(self):
        with tempfile.NamedTemporaryFile(suffix='.mkv') as video:
            output = io.StringIO()
            with (patch.object(detector, 'FrameExtractor') as extractor,
                  patch.object(detector, 'detect_start', return_value=10),
                  patch.object(detector, 'detect_end', return_value=80),
                  patch.object(detector, 'detect_audio_start', return_value=40) as audio,
                  patch.object(detector.shutil, 'which', return_value='/usr/bin/ffmpeg'),
                  redirect_stdout(output)):
                extractor.return_value.probe_duration.return_value = 100
                self.assertEqual(detector.main([video.name, '--ffmpeg', 'ffmpeg']), 0)
            audio.assert_called_once()
            result = json.loads(next(line.removeprefix('ASMR_RESULT=')
                                     for line in output.getvalue().splitlines()
                                     if line.startswith('ASMR_RESULT=')))
            self.assertEqual(result['events'], [])
            self.assertEqual(result['onset'], 40)
            self.assertEqual(result['chapters'], [[10, 'ASMR'], [40, 'ASMR 正式开始（声音候选）'], [80, '结语 / 录播']])

    @patch.dict("os.environ", {"EMBY_URL": "env-url", "EMBY_TOKEN": "env-token"})
    def test_emby_overrides(self):
        parser = detector.build_parser()
        args = parser.parse_args(["video.mkv"])
        self.assertTrue(args.emby_url == "env-url" and args.emby_token == "env-token")
        args = parser.parse_args(["video.mkv", "--emby-url", "cli", "--emby-token", "override"])
        self.assertEqual((args.emby_url, args.emby_token), ("cli", "override"))

    @patch.dict("os.environ", {"EMBY_DB": "/example/library.db", "ASMR_PROFILES_FILE": "/example/profiles.json"})
    def test_environment_configures_database_and_profiles(self):
        args = detector.build_parser().parse_args(["video.mkv"])
        self.assertEqual(args.emby_db, "/example/library.db")
        self.assertEqual(args.profiles, "/example/profiles.json")

    def test_single_ear_impulse_and_plan(self):
        pcm = np.full((30 * 16000, 2), 240, dtype="<i2")
        pcm[159950:160350, 1] = 30000
        onset, events = detector.scan_pcm([pcm[:159999], pcm[159999:]], 40)
        self.assertIsNone(onset)
        self.assertEqual(len(events), 1)
        self.assertAlmostEqual(events[0][0], 50, delta=0.05)
        plan = detector.chapter_plan(40, 70, onset, events)
        self.assertEqual([s for s, _ in plan], [40, 70])

    def test_single_sample_click_is_detected(self):
        pcm = np.full((10 * 16000, 2), 180, dtype="<i2")
        pcm[5 * 16000, 0] = 30000
        events = detector.scan_pcm([pcm], 0)[1]
        self.assertEqual(len(events), 1)
        self.assertAlmostEqual(events[0][0], 5, delta=0.02)

    def test_quiet_restart_and_sustained_drop(self):
        pcm = np.zeros((60 * 16000, 2), dtype="<i2")
        pcm[160000:320000] = 600
        self.assertEqual(detector.scan_pcm([pcm], 0)[1], [])
        pcm[:320000] = 3000
        pcm[320000:] = 400
        self.assertEqual(detector.scan_pcm([pcm], 0), (20, []))

    def test_sustained_loud_tone_is_not_reported(self):
        # 旧实现会因 loud 条件把整段高音量标成爆音；峰值未达冲击阈值时不应报告。
        pcm = np.full((40 * 16000, 2), 180, dtype="<i2")
        pcm[5 * 16000:35 * 16000, :] = 12000
        self.assertEqual(detector.scan_pcm([pcm], 0)[1], [])

        from_start = np.full((40 * 16000, 2), 12000, dtype="<i2")
        self.assertEqual(detector.scan_pcm([from_start], 0)[1], [])

        # 即使突然出现满幅持续高音，也会因 500 ms 内不衰减而被判定为持续音。
        full_scale = np.full((20 * 16000, 2), 180, dtype="<i2")
        full_scale[5 * 16000:15 * 16000, :] = 30000
        self.assertEqual(detector.scan_pcm([full_scale], 0)[1], [])

    def test_fluctuating_sustained_sound_is_not_an_impact(self):
        pcm = np.full((12 * 16000, 2), 180, dtype='<i2')
        # 持续高音每 80 ms 有一个短低谷，不应把每次恢复拆成爆音。
        for start in range(3 * 16000, 9 * 16000, 1280):
            pcm[start:start + 960] = 30000
        self.assertEqual(detector.scan_pcm([pcm], 0)[1], [])

    def test_distinct_impacts_are_not_capped(self):
        pcm = np.full((30 * 16000, 2), 180, dtype='<i2')
        for sec in (5, 10, 15, 20):
            pcm[sec * 16000:sec * 16000 + 160, 0] = 30000
        self.assertEqual(len(detector.scan_pcm([pcm], 0)[1]), 4)

    def test_sustained_high_volume_updates_background(self):
        pcm = np.full((65 * 16000, 2), 180, dtype="<i2")
        pcm[20 * 16000:55 * 16000, :] = 12000
        pcm[60 * 16000:60 * 16000 + 320, 0] = 30000
        # 高音量已进入背景，60s 处的撞击相对背景不足 24 dB，不应误报。
        self.assertEqual(detector.scan_pcm([pcm], 0)[1], [])

        # 突增后持续的满幅高音也必须进入背景，且不能在后续产生误报。
        full = np.full((65 * 16000, 2), 180, dtype="<i2")
        full[20 * 16000:55 * 16000, :] = 30000
        full[60 * 16000:60 * 16000 + 320, 0] = 30000
        self.assertEqual(detector.scan_pcm([full], 0)[1], [])

    def test_short_burst_is_reported_but_abrupt_sustained_step_is_not(self):
        burst = np.full((15 * 16000, 2), 180, dtype="<i2")
        burst[3 * 16000:3 * 16000 + 1600, :] = 30000  # 100 ms 突发
        events = detector.scan_pcm([burst], 0)[1]
        self.assertEqual(len(events), 1)
        self.assertAlmostEqual(events[0][0], 3, delta=0.05)

        sustained = np.full((15 * 16000, 2), 180, dtype="<i2")
        sustained[5 * 16000:7 * 16000, :] = 30000  # 突增后持续 2 秒
        self.assertEqual(detector.scan_pcm([sustained], 0)[1], [])

    def test_one_second_impact_with_decay_is_reported(self):
        pcm = np.full((15 * 16000, 2), 180, dtype='<i2')
        decay = np.linspace(30000, 3000, 16000).astype('<i2')
        pcm[5 * 16000:6 * 16000, 0] = decay
        events = detector.scan_pcm([pcm], 0)[1]
        self.assertEqual(len(events), 1)
        self.assertAlmostEqual(events[0][0], 5, delta=0.05)

    def test_stereo_channels_are_independent(self):
        # 左声道持续高音进入左耳背景，不应压低右耳瞬时撞击的判定。
        pcm = np.full((12 * 16000, 2), 180, dtype="<i2")
        pcm[:, 0] = 12000
        pcm[5 * 16000:5 * 16000 + 160, 1] = 30000
        events = detector.scan_pcm([pcm], 0)[1]
        self.assertEqual(len(events), 1)
        self.assertAlmostEqual(events[0][0], 5, delta=0.05)

    def test_partial_tail_buffer_click_is_detected(self):
        # 末尾不足 200 ms 的 partial buffer 中的撞击也不能被丢弃。
        pcm = np.full((10 * 16000 + 1000, 2), 180, dtype="<i2")
        pcm[-900:-500, 0] = 30000
        events = detector.scan_pcm([pcm[:159999], pcm[159999:]], 0)[1]
        self.assertEqual(len(events), 1)
        self.assertAlmostEqual(events[0][0], 10.006, delta=0.05)

    def test_iter_stereo_pcm_handles_odd_chunk_boundaries(self):
        frames = np.array(
            [(100, -100), (200, -200), (300, -300), (400, -400)], dtype="<i2"
        )
        raw = frames.tobytes() + b"\x01\x02"  # 末尾不完整立体声帧应被忽略

        class ChunkStream:
            def __init__(self, data, chunk_size):
                self.data = data
                self.chunk_size = chunk_size
                self.pos = 0

            def read(self, _size):
                if self.pos >= len(self.data):
                    return b""
                end = min(len(self.data), self.pos + self.chunk_size)
                chunk = self.data[self.pos:end]
                self.pos = end
                return chunk

        blocks = list(
            detector._iter_stereo_pcm(ChunkStream(raw, 3), chunk_bytes=64000)
        )
        merged = np.concatenate(blocks, axis=0)
        self.assertEqual(merged.tolist(), frames.tolist())

    def test_crescendo_is_not_reported(self):
        total = 25 * 16000
        pcm = np.full((total, 2), 180, dtype="<i2")
        start, stop = 5 * 16000, 15 * 16000
        ramp = np.linspace(180, 30000, stop - start).astype("<i2")
        pcm[start:stop, :] = ramp[:, None]
        self.assertEqual(detector.scan_pcm([pcm], 0)[1], [])

    def test_normal_taps_are_ignored(self):
        pcm = np.full((35 * 16000, 2), 180, dtype="<i2")
        for sec in range(10, 31):
            pcm[sec * 16000:sec * 16000 + 400, :] = 25000
        self.assertEqual(detector.scan_pcm([pcm], 0)[1], [])

    def test_merged_impacts_retain_recovery(self):
        pcm = np.full((30 * 16000, 2), 180, dtype="<i2")
        pcm[10 * 16000:10 * 16000 + 320, 0] = 30000
        pcm[11 * 16000 + 8000:11 * 16000 + 8000 + 320, 1] = 30000
        events = detector.scan_pcm([pcm], 0)[1]
        self.assertEqual(len(events), 1)
        self.assertAlmostEqual(events[0][0], 10, delta=0.05)
        self.assertAlmostEqual(events[0][1], 11.52, delta=0.1)
        plan = detector.chapter_plan(1, 30, None, events)
        self.assertEqual(
            [s for s, _ in plan],
            [1, 30],
        )

    def test_merge_chapter_rows_preserves_foreign_chapters(self):
        managed_dir = "%MetadataPath%/library/ab/abcdef/chapters"
        existing = [
            (
                0,
                "开播闲聊",
                f"{managed_dir}/111_0.jpg",
                111,
                0,
            ),
            (
                10 * detector.TICKS_PER_SECOND,
                "用户自定义",
                "/custom.jpg",
                222,
                1,
            ),
            (
                20 * detector.TICKS_PER_SECOND,
                "ASMR",
                f"{managed_dir}/111_{20 * detector.TICKS_PER_SECOND}.jpg",
                111,
                0,
            ),
        ]
        new_rows = [
            (0, "开播闲聊", "/new/0.jpg", 999),
            (10 * detector.TICKS_PER_SECOND, "ASMR", "/new/10.jpg", 999),
            (30 * detector.TICKS_PER_SECOND, "结语 / 录播", "/new/30.jpg", 999),
        ]
        merged = detector.merge_chapter_rows(
            existing, new_rows, managed_image_dir=managed_dir
        )
        self.assertEqual(
            [(ticks, name) for ticks, name, *_ in merged],
            [
                (0, "开播闲聊"),
                (10 * detector.TICKS_PER_SECOND, "用户自定义"),
                (30 * detector.TICKS_PER_SECOND, "结语 / 录播"),
            ],
        )
        self.assertEqual(merged[1][2:], ("/custom.jpg", 222, 1))
        self.assertEqual(merged[0][3], 999)

    def test_merge_chapter_rows_requires_confirmed_tool_ownership(self):
        managed_dir = "%MetadataPath%/library/ab/abcdef/chapters"
        existing = [
            (
                0,
                "开播闲聊",
                f"{managed_dir}/111_0.jpg",
                111,
                0,
            ),
            (
                5 * detector.TICKS_PER_SECOND,
                "ASMR",
                f"{managed_dir}/111_{5 * detector.TICKS_PER_SECOND}.jpg",
                111,
                1,
            ),
            (
                10 * detector.TICKS_PER_SECOND,
                "ASMR",
                "/custom/10.jpg",
                222,
                0,
            ),
            (
                15 * detector.TICKS_PER_SECOND,
                "ASMR",
                f"{managed_dir}/111_{15 * detector.TICKS_PER_SECOND}.png",
                111,
                0,
            ),
        ]
        new_rows = [
            (0, "开播闲聊", None, 999),
            (5 * detector.TICKS_PER_SECOND, "ASMR", None, 999),
            (10 * detector.TICKS_PER_SECOND, "ASMR", None, 999),
            (15 * detector.TICKS_PER_SECOND, "ASMR", None, 999),
            (20 * detector.TICKS_PER_SECOND, "ASMR", None, 999),
        ]
        merged = detector.merge_chapter_rows(
            existing, new_rows, managed_image_dir=managed_dir
        )
        self.assertEqual(
            [ticks for ticks, *_ in merged],
            [
                0,
                5 * detector.TICKS_PER_SECOND,
                10 * detector.TICKS_PER_SECOND,
                15 * detector.TICKS_PER_SECOND,
                20 * detector.TICKS_PER_SECOND,
            ],
        )
        # 仅 0s 的工具章节被替换；同名但 marker/路径不同的章节原样保留。
        self.assertEqual(merged[0][3], 999)
        self.assertEqual(
            merged[1][2:],
            (
                f"{managed_dir}/111_{5 * detector.TICKS_PER_SECOND}.jpg",
                111,
                1,
            ),
        )
        self.assertEqual(merged[2][2:], ("/custom/10.jpg", 222, 0))
        self.assertEqual(merged[3][2], f"{managed_dir}/111_{15 * detector.TICKS_PER_SECOND}.png")
        self.assertEqual(merged[4][2:], (None, 999, 0))

        # 缺少归属上下文时采取保守策略：不替换任何已有章节，只添加非冲突新章节。
        conservative = detector.merge_chapter_rows(existing, new_rows)
        self.assertEqual(
            [ticks for ticks, *_ in conservative],
            [
                0,
                5 * detector.TICKS_PER_SECOND,
                10 * detector.TICKS_PER_SECOND,
                15 * detector.TICKS_PER_SECOND,
                20 * detector.TICKS_PER_SECOND,
            ],
        )
        self.assertEqual(
            conservative[:4],
            [
                (int(row[0]), row[1], row[2], row[3], row[4])
                for row in existing
            ],
        )
        self.assertEqual(conservative[4][2:], (None, 999, 0))

    def test_algorithm_version_shared_with_monitor(self):
        self.assertEqual(detector.ALGORITHM_VERSION, asmr_version.ALGORITHM_VERSION)

    def _create_emby_db(self, tmp):
        db_path = os.path.join(tmp, "data", "library.db")
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        conn = sqlite3.connect(db_path)
        conn.execute(
            "CREATE TABLE MediaItems (Id TEXT, Path TEXT, guid BLOB, DateModified INTEGER)"
        )
        conn.execute(
            "CREATE TABLE Chapters3 (ItemId TEXT, ChapterIndex INTEGER, "
            "StartPositionTicks INTEGER, Name TEXT, ImagePath TEXT, "
            "ImageDateModified INTEGER, MarkerType INTEGER)"
        )
        return db_path, conn

    def test_update_emby_chapters_preserves_foreign_and_conflicts(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path, conn = self._create_emby_db(tmp)
            u = uuid.UUID(int=1)
            guid = u.bytes_le
            u_hex = u.hex
            video = "/record/test.mkv"
            conn.execute(
                "INSERT INTO MediaItems VALUES (?, ?, ?, ?)",
                ("item1", video, guid, 111),
            )
            managed_dir = f"%MetadataPath%/library/{u_hex[:2]}/{u_hex}/chapters"
            conn.executemany(
                "INSERT INTO Chapters3 VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    ("item1", 0, 0, "开播闲聊", f"{managed_dir}/111_0.jpg", 111, 0),
                    (
                        "item1",
                        1,
                        10 * detector.TICKS_PER_SECOND,
                        "用户自定义",
                        "/custom.jpg",
                        222,
                        1,
                    ),
                    (
                        "item1",
                        2,
                        20 * detector.TICKS_PER_SECOND,
                        "ASMR",
                        "/custom/asr.jpg",
                        222,
                        0,
                    ),
                ],
            )
            conn.commit()
            conn.close()

            plan = [
                (0, "开播闲聊"),
                (10, "ASMR"),
                (20, "ASMR"),
                (30, "结语 / 录播"),
            ]
            with patch.object(detector, "extract_chapter_thumbnail", return_value=False):
                item_id = detector.update_emby_chapters(video, 0, 40, db_path, plan)

            self.assertEqual(item_id, "item1")
            conn = sqlite3.connect(db_path)
            rows = conn.execute(
                "SELECT StartPositionTicks, Name, ImagePath, ImageDateModified, MarkerType "
                "FROM Chapters3 WHERE ItemId = ? ORDER BY ChapterIndex",
                ("item1",),
            ).fetchall()
            conn.close()
            self.assertEqual(
                [(r[0], r[1]) for r in rows],
                [
                    (0, "开播闲聊"),
                    (10 * detector.TICKS_PER_SECOND, "用户自定义"),
                    (20 * detector.TICKS_PER_SECOND, "ASMR"),
                    (30 * detector.TICKS_PER_SECOND, "结语 / 录播"),
                ],
            )
            self.assertEqual(rows[1][2:], ("/custom.jpg", 222, 1))
            self.assertEqual(rows[2][2:], ("/custom/asr.jpg", 222, 0))

    def test_update_replaces_default_chapters_including_conflicting_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path, conn = self._create_emby_db(tmp)
            video = "/record/test.mkv"
            conn.execute("INSERT INTO MediaItems VALUES (?, ?, ?, ?)",
                         ("item1", video, uuid.UUID(int=1).bytes_le, 111))
            conn.executemany("INSERT INTO Chapters3 VALUES (?, ?, ?, ?, ?, ?, ?)", [
                ("item1", 0, 0, "章节 1", None, None, 0),
                ("item1", 1, 180 * detector.TICKS_PER_SECOND, "章节 2", None, None, 0),
                ("item1", 2, 400 * detector.TICKS_PER_SECOND, "用户自定义", "/custom.jpg", 222, 1),
            ])
            conn.commit()
            conn.close()
            with patch.object(detector, "extract_chapter_thumbnail", return_value=False):
                detector.update_emby_chapters(video, 180, 600, db_path, [(180, "ASMR"), (600, "结语 / 录播")])
            conn = sqlite3.connect(db_path)
            rows = conn.execute("SELECT StartPositionTicks, Name FROM Chapters3 ORDER BY ChapterIndex").fetchall()
            conn.close()
            self.assertEqual(rows, [(180 * detector.TICKS_PER_SECOND, "ASMR"),
                                    (400 * detector.TICKS_PER_SECOND, "用户自定义"),
                                    (600 * detector.TICKS_PER_SECOND, "结语 / 录播")])

    def test_update_emby_chapters_rolls_back_on_write_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path, conn = self._create_emby_db(tmp)
            video = "/record/test.mkv"
            conn.execute(
                "INSERT INTO MediaItems VALUES (?, ?, ?, ?)",
                ("item1", video, uuid.UUID(int=1).bytes_le, 111),
            )
            conn.execute(
                "INSERT INTO Chapters3 VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    "item1",
                    0,
                    5 * detector.TICKS_PER_SECOND,
                    "用户自定义",
                    "/custom.jpg",
                    222,
                    1,
                ),
            )
            conn.execute(
                "CREATE TRIGGER fail_last BEFORE INSERT ON Chapters3 "
                "WHEN NEW.Name = '结语 / 录播' "
                "BEGIN SELECT RAISE(ABORT, 'boom'); END"
            )
            conn.commit()
            conn.close()

            plan = [(0, "开播闲聊"), (30, "结语 / 录播")]
            with patch.object(detector, "extract_chapter_thumbnail", return_value=False):
                with self.assertRaises(sqlite3.Error):
                    detector.update_emby_chapters(video, 0, 40, db_path, plan)

            conn = sqlite3.connect(db_path)
            rows = conn.execute(
                "SELECT StartPositionTicks, Name, ImagePath, ImageDateModified, MarkerType "
                "FROM Chapters3 WHERE ItemId = ?",
                ("item1",),
            ).fetchall()
            conn.close()
            self.assertEqual(
                rows,
                [(5 * detector.TICKS_PER_SECOND, "用户自定义", "/custom.jpg", 222, 1)],
            )

    def test_cache_is_per_file(self):
        for path, dark in (("a", True), ("b", False)):
            extractor = detector.FrameExtractor(path)
            frame = np.full((40, 40, 3), 0 if dark else 150, dtype=np.uint8)
            with patch.object(extractor, "get_frame", return_value=frame), patch.object(detector.OcrEngine, "read", return_value=""):
                self.assertEqual(detector._ocr_is_end_frame(detector.OcrEngine(), extractor, 1)[0], dark)
