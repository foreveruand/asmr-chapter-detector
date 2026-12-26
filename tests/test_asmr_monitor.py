import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src import asmr_monitor


class ProcessVideoResultTests(unittest.TestCase):
    def setUp(self):
        self.state = Mock()
        self.common_patches = [
            patch.object(asmr_monitor, "is_file_recording", return_value=False),
            patch.object(asmr_monitor, "wait_for_emby_item", return_value=True),
        ]
        for mocked in self.common_patches:
            mocked.start()
            self.addCleanup(mocked.stop)

    @patch.object(asmr_monitor.subprocess, "run")
    def test_success_records_times_from_result_line(self, run):
        run.return_value = SimpleNamespace(
            returncode=0,
            stdout='progress output\nASMR_RESULT={"version": 2, "start_sec": 123, "end_sec": 456}\n',
            stderr="",
        )

        result = asmr_monitor.process_video_file(
            "/record/video.mkv", "detector.py", "library.db", "http://emby", "token", self.state
        )

        self.assertTrue(result)
        self.assertNotIn("--emby-token", run.call_args.args[0])
        self.assertNotIn("--emby-url", run.call_args.args[0])
        self.assertEqual(run.call_args.kwargs["env"]["EMBY_TOKEN"], "token")
        self.state.mark_success.assert_called_once_with(
            "/record/video.mkv", 123, 456, version=2
        )
        self.state.mark_failed.assert_not_called()

    @patch.object(asmr_monitor.subprocess, "run")
    def test_default_detector_uses_module(self, run):
        run.return_value = SimpleNamespace(
            returncode=0,
            stdout='ASMR_RESULT={"version": 2, "start_sec": 123, "end_sec": 456}\n',
            stderr="",
        )
        asmr_monitor.process_video_file(
            "/record/video.mkv", None, "library.db", "http://emby", "token", self.state
        )
        self.assertEqual(run.call_args.args[0][1:3], ["-m", "src.asmr_detector"])
        self.assertEqual(run.call_args.kwargs["cwd"], Path(asmr_monitor.__file__).resolve().parent.parent)

    def test_invalid_or_missing_result_never_marks_success(self):
        outputs = [
            "ordinary output without result",
            'ASMR_RESULT=[{"start_sec": 1, "end_sec": 2}]',
            'ASMR_RESULT={"start_sec": "1", "end_sec": 2}',
            'ASMR_RESULT={"start_sec": 1, "end_sec": true}',
            'ASMR_RESULT={"start_sec": 1}',
            'ASMR_RESULT={"start_sec": 1, "end_sec": 2}',
            'ASMR_RESULT={"version": 0, "start_sec": 1, "end_sec": 2}',
            'ASMR_RESULT={"version": "2", "start_sec": 1, "end_sec": 2}',
            'ASMR_RESULT={"version": true, "start_sec": 1, "end_sec": 2}',
            'prefix ASMR_RESULT={"start_sec": 1, "end_sec": 2}',
            'ASMR_RESULT={not json}',
        ]
        for stdout in outputs:
            with self.subTest(stdout=stdout), patch.object(
                asmr_monitor.subprocess,
                "run",
                return_value=SimpleNamespace(returncode=0, stdout=stdout, stderr=""),
            ):
                state = Mock()
                result = asmr_monitor.process_video_file(
                    "/record/video.mkv", "detector.py", "library.db", "http://emby", "token", state
                )
                self.assertFalse(result)
                state.mark_success.assert_not_called()
                state.mark_failed.assert_called_once()

    @patch.object(asmr_monitor.subprocess, "run")
    def test_nonzero_exit_does_not_read_as_success(self, run):
        run.return_value = SimpleNamespace(
            returncode=1,
            stdout='ASMR_RESULT={"start_sec": 1, "end_sec": 2}',
            stderr="failed",
        )
        result = asmr_monitor.process_video_file(
            "/record/video.mkv", "detector.py", "library.db", "http://emby", "token", self.state
        )
        self.assertFalse(result)
        self.state.mark_success.assert_not_called()
        self.state.mark_failed.assert_called_once()

    @patch.object(asmr_monitor.subprocess, "run")
    def test_written_chapters_are_only_refreshed_after_failure(self, run):
        run.return_value = SimpleNamespace(
            returncode=3,
            stdout='ASMR_RESULT={"version": 4, "start_sec": 123, "end_sec": 456}\n'
                   'ASMR_WRITTEN={"item_id": 10}\n',
            stderr="refresh failed",
        )
        self.assertFalse(asmr_monitor.process_video_file(
            "/record/video.mkv", "detector.py", "library.db", "http://emby", "token", self.state
        ))
        self.state.mark_refresh_pending.assert_called_once_with(
            "/record/video.mkv", 10, {"version": 4, "start_sec": 123, "end_sec": 456}
        )
        self.state.mark_failed.assert_not_called()

        self.state.reset_mock()
        self.state.get_refresh_pending.return_value = {
            "item_id": 10, "version": 4, "start_sec": 123, "end_sec": 456,
        }
        with patch.object(asmr_monitor, "refresh_item", return_value=True):
            self.assertTrue(asmr_monitor.process_video_file(
                "/record/video.mkv", "detector.py", "library.db", "http://emby", "token", self.state
            ))
        run.assert_called_once()
        self.state.mark_success.assert_called_once_with("/record/video.mkv", 123, 456, version=4)

    def test_waiting_for_emby_does_not_count_as_detection_failure(self):
        with patch.object(asmr_monitor, "wait_for_emby_item", return_value=False):
            self.assertFalse(asmr_monitor.process_video_file(
                "/record/video.mkv", "detector.py", "library.db", "http://emby", "token", self.state
            ))
        self.state.mark_waiting.assert_called_once()
        self.state.mark_failed.assert_not_called()

    @patch.object(asmr_monitor.subprocess, "run")
    def test_timeout_after_commit_remembers_pending_refresh(self, run):
        run.side_effect = subprocess.TimeoutExpired(
            "detector", 1200,
            output=b'ASMR_RESULT={"version":4,"start_sec":1,"end_sec":5}\nASMR_WRITTEN={"item_id":10}\n',
        )
        self.assertFalse(asmr_monitor.process_video_file(
            "/record/video.mkv", "detector.py", "library.db", "http://emby", "token", self.state
        ))
        self.state.mark_refresh_pending.assert_called_once()
        self.state.mark_failed.assert_not_called()


class StateManagerVersionTests(unittest.TestCase):
    @patch.dict(os.environ, {"ASMR_WATCH_DIR": "/example/recordings", "EMBY_DB": "/example/library.db",
                             "ASMR_STATE_FILE": "/example/state.json"}, clear=True)
    def test_environment_configures_paths(self):
        args = asmr_monitor.build_parser().parse_args([])
        self.assertEqual(args.watch_dir, "/example/recordings")
        self.assertEqual(args.emby_db, "/example/library.db")
        self.assertEqual(args.state_file, "/example/state.json")

    def test_temp_directory_defaults_to_video_parent(self):
        with (patch.object(asmr_monitor.glob, "glob", return_value=[]) as glob,
              patch.object(asmr_monitor.os.path, "getsize", return_value=1),
              patch.object(asmr_monitor.time, "sleep"),
              patch.dict(os.environ, {}, clear=True)):
            self.assertFalse(asmr_monitor.is_file_recording("/example/recordings/video.mkv"))
        self.assertEqual(glob.call_args.args[0], "/example/recordings/temp/*video*.parts")

    def test_processing_version_uses_shared_algorithm_version(self):
        from src import asmr_version

        self.assertEqual(asmr_monitor.PROCESSING_VERSION, asmr_version.ALGORITHM_VERSION)

    def test_default_pattern_matches_all_mkv_recordings(self):
        args = asmr_monitor.build_parser().parse_args([])
        self.assertEqual(args.pattern, "*.mkv")

    def test_versioned_success_reprocessing(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = os.path.join(tmp, "state.json")
            with open(state_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "old_success.mkv": {"status": "success", "start_sec": 1, "end_sec": 2},
                        "old_version.mkv": {"status": "success", "version": 1},
                        "bool_version.mkv": {"status": "success", "version": True},
                        "skipped.mkv": {"status": "skipped_incomplete", "attempts": 3, "version": asmr_monitor.PROCESSING_VERSION},
                        "old_skipped.mkv": {"status": "skipped_incomplete", "attempts": 3, "version": 1},
                        "ignored.mkv": {"status": "ignored"},
                        "failed.mkv": {"status": "failed", "attempts": 1},
                    },
                    f,
                )
            manager = asmr_monitor.StateManager(state_path)
            self.assertFalse(manager.is_processed("/record/old_success.mkv"))
            self.assertFalse(manager.is_processed("/record/old_version.mkv"))
            self.assertFalse(manager.is_processed("/record/bool_version.mkv"))
            self.assertTrue(manager.is_processed("/record/skipped.mkv"))
            self.assertTrue(manager.is_processed("/record/old_skipped.mkv"))
            self.assertTrue(manager.is_processed("/record/ignored.mkv"))
            self.assertFalse(manager.is_processed("/record/failed.mkv"))

            manager.mark_success("/record/old_success.mkv", 3, 4, version=asmr_monitor.PROCESSING_VERSION)
            self.assertTrue(manager.is_processed("/record/old_success.mkv"))
            with open(state_path, "r", encoding="utf-8") as f:
                saved = json.load(f)
            self.assertEqual(saved["old_success.mkv"]["version"], asmr_monitor.PROCESSING_VERSION)

            self.assertTrue(manager.prepare_retry("/record/old_skipped.mkv"))
            self.assertFalse(manager.is_processed("/record/old_skipped.mkv"))
            self.assertEqual(manager.get_attempts("/record/old_skipped.mkv"), 0)
            self.assertFalse(manager.prepare_retry("/record/ignored.mkv"))

    def test_waiting_and_refresh_use_backoff_without_losing_attempts(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(asmr_monitor.time, "time", return_value=1000) as clock:
            manager = asmr_monitor.StateManager(os.path.join(tmp, "state.json"))
            manager.mark_failed("video.mkv", "failed")
            manager.mark_waiting("video.mkv", "Emby未入库")
            self.assertEqual(manager.get_attempts("video.mkv"), 1)
            self.assertTrue(manager.is_processed("video.mkv"))
            clock.return_value += asmr_monitor.RETRY_DELAY
            self.assertFalse(manager.is_processed("video.mkv"))
            manager.mark_refresh_pending("video.mkv", 10, {"version": 4, "start_sec": 1, "end_sec": 5})
            self.assertTrue(manager.is_processed("video.mkv"))
            clock.return_value += asmr_monitor.RETRY_DELAY
            self.assertFalse(manager.is_processed("video.mkv"))
            self.assertEqual(manager.get_refresh_pending("video.mkv")["item_id"], 10)

    def test_concurrent_processes_merge_updates_and_reload(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = os.path.join(tmp, "state.json")
            manager = asmr_monitor.StateManager(state_path)
            source = (
                "import sys; from src import asmr_monitor\n"
                "manager = asmr_monitor.StateManager(sys.argv[1])\n"
                "for i in range(30): manager.mark_success(sys.argv[2], i, i+1)\n"
            )
            processes = [subprocess.Popen([sys.executable, "-c", source, state_path, name])
                         for name in ("one.mkv", "two.mkv")]
            for process in processes:
                self.assertEqual(process.wait(timeout=30), 0)
            self.assertTrue(manager.is_processed("one.mkv"))
            self.assertTrue(manager.is_processed("two.mkv"))
            with open(state_path, encoding="utf-8") as f:
                saved = json.load(f)
            self.assertEqual(set(saved), {"one.mkv", "two.mkv"})

    def test_retry_does_not_modify_state_while_file_is_locked(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = asmr_monitor.StateManager(os.path.join(tmp, "state.json"))
            manager.mark_failed("one.mkv", "failed")
            with patch.object(asmr_monitor, "process_video_file") as run:
                def in_progress(*args):
                    self.assertFalse(asmr_monitor.process_scheduled_video(
                        "one.mkv", "detector.py", "db", "url", "token", manager, retry=True
                    ))
                    self.assertEqual(manager.get_attempts("one.mkv"), 1)
                    return True
                run.side_effect = in_progress
                self.assertTrue(asmr_monitor.process_scheduled_video(
                    "one.mkv", "detector.py", "db", "url", "token", manager
                ))

    def test_corrupt_state_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = os.path.join(tmp, "state.json")
            with open(state_path, "w", encoding="utf-8") as f:
                f.write("invalid")
            with self.assertRaises(asmr_monitor.StateError):
                asmr_monitor.StateManager(state_path)
            with open(state_path, encoding="utf-8") as f:
                self.assertEqual(f.read(), "invalid")


if __name__ == "__main__":
    unittest.main()
