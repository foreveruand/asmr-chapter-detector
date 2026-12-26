#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ASMR 录播文件自动监控与 Emby 章节更新服务。

功能：
1. 定期扫描配置的录播目录，检测所有新增 .mkv 录播文件；
2. 确认录制与转码完成（文件大小稳定、无正在录制的分段临时目录）；
3. 确保 Emby 已入库该条目，随后调用 asmr_detector 自动识别起止时间并更新章节标记；
4. 容错保障：若文件不完整或识别未成功，绝不修改 Emby 章节，保留原样；
5. 按检测算法版本记录处理历史：版本升级后重新处理旧 success 记录，避免重复章节。
"""

from __future__ import annotations

import argparse
import fcntl
import functools
import glob
import hashlib
import json
import logging
import os
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
import urllib.parse
from pathlib import Path
from typing import Optional

from src.asmr_version import ALGORITHM_VERSION

LOGGER = logging.getLogger("asmr_monitor")

#: 与 asmr_detector 共享同一算法版本常量；版本提升后旧 success 记录会重处理。
PROCESSING_VERSION = ALGORITHM_VERSION
RETRY_DELAY = 300


class StateError(RuntimeError):
    """状态文件不可用，不能安全继续处理。"""


def setup_logging(verbose: bool = False, log_file: Optional[str] = None) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if log_file:
        os.makedirs(os.path.dirname(os.path.abspath(log_file)), exist_ok=True)
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setFormatter(formatter)
        handlers.append(file_handler)

    logging.basicConfig(level=level, handlers=handlers, force=True)


def state_locked(method):
    """每次读取最新状态，锁内合并并写回。"""
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with open(self.state_path + ".lock", "a", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                self._load()
                return method(self, *args, **kwargs)
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)
    return wrapper


class StateManager:
    """持久化记录已处理过的文件状态，避免重复扫描。"""

    def __init__(self, state_path: str) -> None:
        self.state_path = state_path
        self._data: dict[str, dict] = {}
        self._load()

    def _load(self) -> None:
        self._data = {}
        if os.path.isfile(self.state_path):
            try:
                with open(self.state_path, "r", encoding="utf-8") as f:
                    self._data = json.load(f)
            except Exception as exc:
                LOGGER.error("加载状态文件失败：%s", exc)
                raise StateError("加载状态文件失败") from exc

    def _save(self) -> None:
        tmp = f"{self.state_path}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.state_path)
        except Exception as exc:
            LOGGER.error("保存状态文件失败：%s", exc)
            raise StateError("保存状态文件失败") from exc

    @state_locked
    def is_processed(self, filepath: str, version: int = PROCESSING_VERSION) -> bool:
        basename = os.path.basename(filepath)
        item = self._data.get(basename)
        if not item:
            return False
        status = item.get("status")
        if status in ("ignored", "skipped_incomplete"):
            return True
        if status == "success":
            stored_version = item.get("version", 0)
            return (
                isinstance(stored_version, int)
                and not isinstance(stored_version, bool)
                and stored_version >= version
            )
        return item.get("next_attempt_at", 0) > time.time()

    @state_locked
    def prepare_retry(self, filepath: str) -> bool:
        """重试指定文件，保留手工忽略和待刷新状态。"""
        basename = os.path.basename(filepath)
        item = self._data.get(basename, {})
        if item.get("status") == "ignored":
            return False
        if item.get("status") != "refresh_pending":
            self._data[basename] = {"status": "failed", "version": PROCESSING_VERSION, "attempts": 0}
            self._save()
        return True

    @state_locked
    def get_refresh_pending(self, filepath: str) -> Optional[dict]:
        item = self._data.get(os.path.basename(filepath), {})
        return item if item.get("status") == "refresh_pending" else None

    @state_locked
    def mark_waiting(self, filepath: str, reason: str) -> None:
        basename = os.path.basename(filepath)
        prev = self._data.get(basename, {})
        self._data[basename] = {
            "status": "waiting", "version": PROCESSING_VERSION,
            "attempts": prev.get("attempts", 0) if prev.get("version") == PROCESSING_VERSION else 0,
            "last_reason": reason,
            "next_attempt_at": time.time() + RETRY_DELAY,
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        self._save()

    @state_locked
    def mark_refresh_pending(self, filepath: str, item_id: object, result: dict) -> None:
        self._data[os.path.basename(filepath)] = {
            "status": "refresh_pending", "item_id": item_id,
            "start_sec": result["start_sec"], "end_sec": result["end_sec"],
            "version": result["version"], "last_reason": "Emby刷新失败",
            "next_attempt_at": time.time() + RETRY_DELAY,
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        self._save()

    @state_locked
    def get_attempts(self, filepath: str) -> int:
        basename = os.path.basename(filepath)
        item = self._data.get(basename)
        return item.get("attempts", 0) if item else 0

    @state_locked
    def mark_success(
        self,
        filepath: str,
        start_sec: int,
        end_sec: int,
        version: int = PROCESSING_VERSION,
    ) -> None:
        basename = os.path.basename(filepath)
        self._data[basename] = {
            "status": "success",
            "version": version,
            "start_sec": start_sec,
            "end_sec": end_sec,
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        self._save()

    @state_locked
    def mark_failed(
        self,
        filepath: str,
        reason: str,
        max_retries: int = 3,
        version: int = PROCESSING_VERSION,
    ) -> None:
        basename = os.path.basename(filepath)
        prev = self._data.get(basename, {})
        previous_version = prev.get("version", 0)
        attempts = (prev.get("attempts", 0) if previous_version == version else 0) + 1
        status = "failed" if attempts < max_retries else "skipped_incomplete"
        self._data[basename] = {
            "status": status,
            "version": version,
            "attempts": attempts,
            "last_reason": reason,
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        self._save()


def is_file_recording(video_path: str, temp_dir: str | None = None) -> bool:
    """检查文件是否仍处于录制或合并阶段。"""
    stem = Path(video_path).stem
    temp_dir = temp_dir or os.getenv("ASMR_TEMP_DIR") or str(Path(video_path).parent / "temp")
    # 检查 temp 目录下是否存在同名 .parts 正在写入目录
    parts_pattern = os.path.join(temp_dir, f"*{stem}*.parts")
    if glob.glob(parts_pattern):
        return True

    # 检查文件大小是否在近期变动
    try:
        s1 = os.path.getsize(video_path)
        time.sleep(2)
        s2 = os.path.getsize(video_path)
        if s1 != s2:
            return True
    except OSError:
        return True

    return False


def wait_for_emby_item(db_path: str, video_path: str, emby_url: str, emby_token: str, max_wait: int = 60) -> bool:
    """检查 Emby 数据库中是否已有该条目，若无则触发 Emby 库扫描并短暂等待。"""
    basename = os.path.basename(video_path)
    stem = os.path.splitext(basename)[0]

    def _check() -> bool:
        if not os.path.isfile(db_path):
            return False
        try:
            conn = sqlite3.connect(db_path, timeout=5)
            row = conn.execute(
                "SELECT Id FROM MediaItems WHERE Path LIKE ? LIMIT 1",
                (f"%{stem}%",),
            ).fetchone()
            conn.close()
            return row is not None
        except sqlite3.Error:
            return False

    if _check():
        return True

    LOGGER.info("条目尚未进入 Emby 媒体库，发送扫描请求并等待入库...")
    refresh_url = f"{emby_url.rstrip('/')}/emby/Library/Refresh"
    try:
        req = urllib.request.Request(
            refresh_url,
            data=b"",
            method="POST",
            headers={"X-Emby-Token": emby_token},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            LOGGER.debug("触发 Emby 媒体库刷新响应：%s", resp.status)
    except Exception as exc:
        LOGGER.warning("请求 Emby 库刷新异常：%s", exc)

    start_wait = time.time()
    while time.time() - start_wait < max_wait:
        time.sleep(5)
        if _check():
            LOGGER.info("Emby 已检测到条目：%s", basename)
            return True

    LOGGER.warning("等待 %ds 后 Emby 仍未入库该文件，将在下个周期重试", max_wait)
    return False


def parse_detector_output(output: str) -> tuple[Optional[dict], Optional[object]]:
    """读取检测结果和事务提交标记。"""
    def read_one(prefix: str) -> object:
        values = [line[len(prefix):] for line in output.splitlines() if line.startswith(prefix)]
        if len(values) != 1:
            return None
        try:
            return json.loads(values[0])
        except (ValueError, TypeError):
            return None

    result = read_one("ASMR_RESULT=")
    if not isinstance(result, dict) or any(
        not isinstance(result.get(key), int) or isinstance(result.get(key), bool)
        for key in ("version", "start_sec", "end_sec")
    ) or result["version"] < 1 or result["start_sec"] < 0 or result["end_sec"] <= result["start_sec"]:
        result = None

    written = read_one("ASMR_WRITTEN=")
    item_id = written.get("item_id") if isinstance(written, dict) else None
    if isinstance(item_id, bool) or not isinstance(item_id, (int, str)) or not str(item_id):
        item_id = None
    return result, item_id


def refresh_item(item_id: object, emby_url: str, emby_token: str) -> bool:
    url = f"{emby_url.rstrip('/')}/emby/Items/{urllib.parse.quote(str(item_id), safe='')}/Refresh?Recursive=false"
    req = urllib.request.Request(url, data=b"", method="POST", headers={
        "X-Emby-Token": emby_token, "Content-Type": "application/json", "Accept": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=20):
            return True
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        LOGGER.warning("Emby 条目刷新失败：%s", exc)
        return False


def process_video_file(
    video_path: str,
    detector_script: str,
    emby_db: str,
    emby_url: str,
    emby_token: str,
    state_mgr: StateManager,
    timeout: int = 1200,
) -> bool:
    """对单个录播文件执行识别与覆盖。"""
    basename = os.path.basename(video_path)
    LOGGER.info("=" * 60)
    LOGGER.info("开始处理新增录播文件：%s", basename)

    pending = state_mgr.get_refresh_pending(video_path)
    if isinstance(pending, dict):
        if refresh_item(pending["item_id"], emby_url, emby_token):
            state_mgr.mark_success(video_path, pending["start_sec"], pending["end_sec"], version=pending["version"])
            LOGGER.info("Emby 条目刷新成功：%s", basename)
            return True
        state_mgr.mark_refresh_pending(video_path, pending["item_id"], pending)
        return False

    # 确认文件未在录制写入中
    if is_file_recording(video_path):
        LOGGER.info("文件仍处于录制或转码状态，跳过等待下次扫描：%s", basename)
        return False

    # 确认 Emby 已入库
    if not wait_for_emby_item(emby_db, video_path, emby_url, emby_token):
        state_mgr.mark_waiting(video_path, "Emby未入库")
        return False

    # 调用 asmr_detector 执行识别与覆盖
    cmd = [
        sys.executable,
        *([detector_script] if detector_script else ["-m", "src.asmr_detector"]),
        video_path,
        "--update-emby",
        "--emby-db",
        emby_db,
    ]

    LOGGER.info("调用检测程序：%s", " ".join(cmd))
    try:
        proc = subprocess.run(
            cmd,
            env={**os.environ, "EMBY_URL": emby_url, "EMBY_TOKEN": emby_token},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            timeout=timeout,
            cwd=None if detector_script else Path(__file__).resolve().parent.parent,
        )
        result, item_id = parse_detector_output(proc.stdout)
        if proc.returncode == 0:
            if result is None:
                LOGGER.warning("检测程序未输出合法的 ASMR_RESULT，不能标记成功：%s", basename)
                state_mgr.mark_failed(video_path, "检测结果缺失或非法")
                return False

            for line in proc.stdout.splitlines():
                if "ASMR 开始" in line or "ASMR 结束" in line or "ASMR 时长" in line:
                    LOGGER.info("  %s", line.strip())
            state_mgr.mark_success(
                video_path,
                result["start_sec"],
                result["end_sec"],
                version=result["version"],
            )
            LOGGER.info("文件识别并更新 Emby 成功：%s", basename)
            return True
        elif item_id is not None and result is not None:
            LOGGER.warning("章节已写入，Emby 刷新未完成，将单独重试：%s", basename)
            state_mgr.mark_refresh_pending(video_path, item_id, result)
            return False
        else:
            err_msg = proc.stderr.strip() or proc.stdout.strip()
            LOGGER.warning(
                "文件未能成功识别 ASMR（可能录像不完整或无结束标志）：%s\n"
                "错误详情：%s",
                basename,
                err_msg[-300:] if len(err_msg) > 300 else err_msg,
            )
            state_mgr.mark_failed(video_path, f"识别失败(code {proc.returncode})")
            return False
    except subprocess.TimeoutExpired as exc:
        output = exc.stdout or b""
        if isinstance(output, bytes):
            output = output.decode("utf-8", errors="replace")
        result, item_id = parse_detector_output(output)
        if item_id is not None and result is not None:
            LOGGER.warning("章节已写入，但后续处理超时，将单独重试刷新：%s", basename)
            state_mgr.mark_refresh_pending(video_path, item_id, result)
            return False
        partial = exc.stderr or exc.stdout
        if isinstance(partial, bytes):
            partial = partial.decode("utf-8", errors="replace")
        partial = (partial or "").strip()
        LOGGER.error(
            "处理文件超时（%d 分钟）：%s%s",
            timeout // 60,
            basename,
            f"\n超时前最后输出：{partial[-500:]}" if partial else "",
        )
        state_mgr.mark_failed(video_path, "处理超时")
        return False
    except StateError:
        raise
    except Exception as exc:
        LOGGER.error("调用检测脚本异常：%s", exc)
        state_mgr.mark_failed(video_path, str(exc))
        return False


def process_scheduled_video(
    video_path: str, detector_script: str, emby_db: str, emby_url: str,
    emby_token: str, state_mgr: StateManager, timeout: int = 1200, *, retry: bool = False,
) -> bool:
    """串行处理同一录播，锁内重新检查状态。"""
    digest = hashlib.sha256(os.path.basename(video_path).encode("utf-8")).hexdigest()
    lock_path = f"{state_mgr.state_path}.processing-{digest}.lock"
    with open(lock_path, "a", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            LOGGER.info("文件正在由另一个进程处理：%s", os.path.basename(video_path))
            return False
        try:
            if retry:
                if not state_mgr.prepare_retry(video_path):
                    LOGGER.warning("文件处于手工忽略状态，未重新处理：%s", os.path.basename(video_path))
                    return False
            elif state_mgr.is_processed(video_path):
                return False
            return process_video_file(video_path, detector_script, emby_db, emby_url, emby_token, state_mgr, timeout)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="录播文件 ASMR 监控与章节更新服务")
    parser.add_argument("--watch-dir", default=os.getenv("ASMR_WATCH_DIR"), help="录播文件目录（或 ASMR_WATCH_DIR）")
    parser.add_argument(
        "--pattern",
        default="*.mkv",
        help="匹配文件名模式（默认匹配所有 mkv 录播）",
    )
    parser.add_argument(
        "--state-file",
        default=os.getenv("ASMR_STATE_FILE", str(Path(__file__).resolve().parent.parent / ".asmr_processed.json")),
        help="状态记录文件路径",
    )
    parser.add_argument(
        "--detector",
        default=os.getenv("ASMR_DETECTOR") or None,
        help="自定义检测脚本路径（默认使用 src.asmr_detector 模块）",
    )
    parser.add_argument(
        "--emby-db",
        default=os.getenv("EMBY_DB", str(Path.home() / ".config/emby/data/library.db")),
        help="Emby 数据库路径",
    )
    parser.add_argument(
        "--emby-url",
        default=os.getenv("EMBY_URL"),
        help="Emby HTTP 地址（覆盖 EMBY_URL）",
    )
    parser.add_argument(
        "--emby-token",
        default=os.getenv("EMBY_TOKEN"),
        help="Emby 管理员 Token（覆盖 EMBY_TOKEN）",
    )
    parser.add_argument("--interval", type=int, default=60, help="扫描轮询间隔（秒）")
    parser.add_argument(
        "--timeout",
        type=int,
        default=1200,
        help="单个文件的识别超时时间（秒）",
    )
    parser.add_argument("--once", action="store_true", help="单次扫描后退出（非常驻模式）")
    parser.add_argument("--retry-file", help="仅重试指定文件一次，保留手工忽略状态")
    parser.add_argument(
        "--log-file",
        default=os.getenv("ASMR_LOG_FILE", str(Path(__file__).resolve().parent.parent / "logs/asmr_monitor.log")),
        help="日志文件路径",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="输出调试日志")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if not args.emby_url or not args.emby_token:
        parser.error("请设置 EMBY_URL 和 EMBY_TOKEN，或指定 --emby-url 和 --emby-token")
    if not args.watch_dir and not args.retry_file:
        parser.error("请设置 ASMR_WATCH_DIR 或指定 --watch-dir")
    setup_logging(args.verbose, log_file=args.log_file)

    LOGGER.info("ASMR 监控服务启动")
    LOGGER.info("监控目录：%s（匹配模式：%s）", args.watch_dir, args.pattern)
    LOGGER.info("轮询间隔：%d 秒，检测版本：%d", args.interval, PROCESSING_VERSION)

    state_mgr = StateManager(args.state_file)

    if args.retry_file:
        video_file = os.path.abspath(args.retry_file)
        if not os.path.isfile(video_file):
            LOGGER.error("指定的录播文件不存在：%s", video_file)
            return 2
        return 0 if process_scheduled_video(
            video_file, args.detector, args.emby_db, args.emby_url, args.emby_token,
            state_mgr, timeout=args.timeout, retry=True,
        ) else 1

    while True:
        try:
            pattern_path = os.path.join(args.watch_dir, args.pattern)
            matched_files = sorted(glob.glob(pattern_path))
            for video_file in matched_files:
                if not state_mgr.is_processed(video_file):
                    process_scheduled_video(
                        video_path=video_file,
                        detector_script=args.detector,
                        emby_db=args.emby_db,
                        emby_url=args.emby_url,
                        emby_token=args.emby_token,
                        state_mgr=state_mgr,
                        timeout=args.timeout,
                    )
        except Exception as exc:
            LOGGER.error("扫描主循环异常：%s", exc, exc_info=True)

        if args.once:
            break

        time.sleep(args.interval)

    return 0


if __name__ == "__main__":
    sys.exit(main())
