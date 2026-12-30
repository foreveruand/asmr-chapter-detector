#!/usr/bin/env python3
"""Small authenticated local-network review and Emby chapter service."""
from __future__ import annotations

import argparse
import base64
from collections import deque
import datetime as dt
import hashlib
import hmac
import io
import json
import logging
import math
import os
from pathlib import Path
import queue
import re
import secrets as token_secrets
import sqlite3
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.getenv("ASMR_WEB_DATA") or ROOT / "web-data").resolve()
DB = DATA / "review.db"
MAX_BODY = 20 * 1024 * 1024
FEATURE_WINDOW_SECONDS = 2.0
MAX_FEATURE_WINDOWS = 60
MAX_REFERENCE_WINDOWS = 15
VIDEO_EXTENSIONS = {".mkv", ".mp4", ".flac", ".mka", ".wav", ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".webm", ".mov"}
LOCK = threading.RLock()
OCR_PROGRESS = {}
EVIDENCE_LOCK = threading.Lock()
WORK = queue.Queue()
EVENTS = deque(maxlen=200)
SERVICE_LOGS = deque(maxlen=500)


class WebLogHandler(logging.Handler):
    """Expose bounded diagnostics without paths, OCR text, or credentials."""
    def emit(self, record):
        try:
            if record.name == 'root' and record.pathname == __file__:
                message = record.getMessage()
            elif record.levelno >= logging.WARNING:
                message = f'{record.name}：检测过程警告或错误，详情请查看服务日志'
            else:
                return
            if record.exc_info:
                exc_type, _, trace = record.exc_info
                frames = []
                while trace:
                    frames.append(f'{trace.tb_frame.f_code.co_name}:{trace.tb_lineno}')
                    trace = trace.tb_next
                message += f'（{exc_type.__name__}；调用位置 {" → ".join(frames[-8:])}）'
            SERVICE_LOGS.append({'time': record.created, 'level': record.levelname, 'message': message})
        except Exception:
            self.handleError(record)


def event(message):
    EVENTS.append({"time": time.time(), "message": message})
SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS profiles(id INTEGER PRIMARY KEY,platform TEXT NOT NULL,name TEXT NOT NULL,config TEXT NOT NULL DEFAULT '{}', UNIQUE(platform,name));
CREATE TABLE IF NOT EXISTS videos(id INTEGER PRIMARY KEY,path TEXT NOT NULL UNIQUE,profile_id INTEGER,status TEXT NOT NULL DEFAULT 'queued',size INTEGER NOT NULL,mtime REAL NOT NULL,error TEXT,updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS segments(id INTEGER PRIMARY KEY,video_id INTEGER NOT NULL,start REAL NOT NULL,end REAL NOT NULL,kind TEXT NOT NULL,review TEXT NOT NULL DEFAULT 'pending',label TEXT NOT NULL DEFAULT '',note TEXT NOT NULL DEFAULT '',source TEXT NOT NULL DEFAULT 'detector',features TEXT,suggestion TEXT NOT NULL DEFAULT '',feature_revision INTEGER NOT NULL DEFAULT 0,FOREIGN KEY(video_id) REFERENCES videos(id));
CREATE TABLE IF NOT EXISTS boundary_samples(segment_id INTEGER PRIMARY KEY, vector TEXT NOT NULL, FOREIGN KEY(segment_id) REFERENCES segments(id) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS emby_results(video_id INTEGER PRIMARY KEY, message TEXT NOT NULL, updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS scan_history(id INTEGER PRIMARY KEY, video_id INTEGER NOT NULL, status TEXT NOT NULL, started REAL NOT NULL, finished REAL, seconds INTEGER NOT NULL DEFAULT 0, error TEXT);
CREATE TABLE IF NOT EXISTS feature_status(segment_id INTEGER PRIMARY KEY, revision INTEGER NOT NULL, status TEXT NOT NULL, completed INTEGER NOT NULL DEFAULT 0, total INTEGER NOT NULL DEFAULT 0, error TEXT);
CREATE TABLE IF NOT EXISTS web_sessions(session_id TEXT PRIMARY KEY, username TEXT NOT NULL, created_at TEXT NOT NULL, expires_at TEXT NOT NULL);
"""


def connect():
    db = sqlite3.connect(DB, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


def migrate_schema(db):
    db.executescript(SCHEMA)
    if "feature_revision" not in {row[1] for row in db.execute("PRAGMA table_info(segments)")}:
        db.execute("ALTER TABLE segments ADD COLUMN feature_revision INTEGER NOT NULL DEFAULT 0")
    if "review_batch" not in {row[1] for row in db.execute("PRAGMA table_info(segments)")}:
        db.execute("ALTER TABLE segments ADD COLUMN review_batch TEXT")
    columns = {row[1] for row in db.execute("PRAGMA table_info(videos)")}
    for name, definition in (("progress_seconds", "INTEGER NOT NULL DEFAULT 0"), ("duration", "REAL"), ("queue_order", "INTEGER NOT NULL DEFAULT 0")):
        if name not in columns:
            db.execute(f"ALTER TABLE videos ADD COLUMN {name} {definition}")


def init():
    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    with connect() as db:
        migrate_schema(db)
        db.execute("UPDATE scan_history SET status='interrupted',finished=? WHERE status='running'", (time.time(),))
        db.execute("UPDATE videos SET status='queued',error='服务中断，已重新排队',progress_seconds=0 WHERE status IN ('queued','running','paused')")
        db.execute("UPDATE videos SET status='cancelled' WHERE status='cancelling'")
        pending = [r[0] for r in db.execute("SELECT id FROM videos WHERE status='queued' ORDER BY queue_order,updated,id")]
        db.execute("UPDATE feature_status SET status='failed',error='服务中断，请重新保存标注' WHERE status IN ('queued','running')")
        from . import auth as auth_mod
        auth_mod.clean_expired_sessions(db)
    for video_id in pending:
        WORK.put(("scan", video_id))


def config_file():
    return DATA / "settings.json"


def secret_file():
    return DATA / "secrets.json"


def private_json(path, data):
    fd, name = tempfile.mkstemp(dir=DATA, prefix=".config-")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(data, output, ensure_ascii=False, indent=2)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def read_json(path):
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as stream:
        data = json.load(stream)
    if not isinstance(data, dict):
        raise ValueError("配置文件格式无效")
    return data


def validate_url(value, schemes):
    if value:
        url = urllib.parse.urlsplit(value)
        if url.scheme not in schemes or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError("地址无效或含凭据")


def settings(db):
    legacy = {r["key"]: r["value"] for r in db.execute("SELECT key,value FROM settings")}
    data = read_json(config_file())
    return {"watch_dir": data.get("watch_dir", legacy.get("watch_dir", os.getenv("ASMR_WATCH_DIR", ""))),
            "mode": data.get("mode", legacy.get("mode", "manual")),
            "schedule": data.get("schedule", legacy.get("schedule", "03:00")),
            "scan_subdirectories": data.get("scan_subdirectories", False),
            "temp_dir": data.get("temp_dir", os.getenv("ASMR_TEMP_DIR", "")),
            "ffmpeg": data.get("ffmpeg", os.getenv("ASMR_FFMPEG", "")),
            "webdav_url": data.get("webdav_url", os.getenv("ASMR_WEBDAV_URL", "")),
            "webdav_user": data.get("webdav_user", os.getenv("ASMR_WEBDAV_USER", "")),
            "emby_url": data.get("emby_url", os.getenv("EMBY_URL", "")),
            "emby_db": data.get("emby_db", os.getenv("EMBY_DB", "")),
            "emby_auto": data.get("emby_auto", False),
            "emby_threshold": data.get("emby_threshold", 1.5),
            "review_threshold": data.get("review_threshold", 2.0),
            "merge_gap": data.get("merge_gap", 180),
            "feature_min_seconds": data.get("feature_min_seconds", 30)}


def media_files(root, scan_subdirectories=False):
    """List up to 2000 accessible files, without traversing symlinked directories."""
    root = Path(root).resolve(strict=True)
    result = []
    visited = 0
    for directory, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not d.startswith('.') and not (Path(directory) / d).is_symlink()) if scan_subdirectories else []
        visited += 1
        if visited > 500:
            break
        for name in sorted(files):
            path = Path(directory) / name
            if path.suffix.lower() in VIDEO_EXTENSIONS and path.is_file() and path.resolve().is_relative_to(root):
                result.append(str(path.relative_to(root)))
                if len(result) >= 2000:
                    return result
    return result


def safe_video(db, video_id):
    row = db.execute("SELECT * FROM videos WHERE id=?", (video_id,)).fetchone()
    if row is None:
        raise ValueError("录播不存在")
    root = settings(db)["watch_dir"]
    if not root:
        raise ValueError("请先配置录播目录")
    path = Path(row["path"]).resolve(strict=True)
    if not path.is_relative_to(Path(root).resolve(strict=True)) or path.suffix.lower() not in VIDEO_EXTENSIONS or not path.is_file():
        raise ValueError("文件不在允许的录播目录")
    return row, path


def enqueue(path, force=False):
    path = Path(path).resolve(strict=True)
    with LOCK, connect() as db:
        root = settings(db)["watch_dir"]
        if not root or not path.is_relative_to(Path(root).resolve(strict=True)) or path.suffix.lower() not in VIDEO_EXTENSIONS or not path.is_file():
            raise ValueError("文件不在允许的录播目录")
        stat = path.stat()
        if time.time() - stat.st_mtime < 120:
            raise ValueError("文件最近仍有写入，暂不分析")
        temp_dir = Path(settings(db)["temp_dir"] or str(path.parent / "temp"))
        if temp_dir.is_dir() and any(path.stem in item.name and item.name.endswith('.parts') for item in temp_dir.iterdir()):
            raise ValueError("文件仍在录制或合并")
        current = db.execute("SELECT * FROM videos WHERE path=?", (str(path),)).fetchone()
        if current and current["status"] in ("running", "queued", "paused", "cancelling"):
            return current["id"]
        if current and not force and current["status"] in ("done", "failed", "cancelled") and current["size"] == stat.st_size and current["mtime"] == stat.st_mtime:
            return current["id"]
        match = re.match(r"^\[[^\]]+\]\[([^\]]+)\]\[([^\]]+)\]", path.name)
        profile_id = None
        if match:
            db.execute("INSERT OR IGNORE INTO profiles(platform,name) VALUES (?,?)", (match[1], match[2]))
            profile_id = db.execute("SELECT id FROM profiles WHERE platform=? AND name=?", (match[1], match[2])).fetchone()[0]
        db.execute("INSERT INTO videos(path,profile_id,status,size,mtime,updated) VALUES(?,?,'queued',?,?,?) ON CONFLICT(path) DO UPDATE SET status='queued',profile_id=excluded.profile_id,size=excluded.size,mtime=excluded.mtime,error=NULL,updated=excluded.updated,progress_seconds=0,duration=NULL", (str(path), profile_id, stat.st_size, stat.st_mtime, time.time()))
        video_id = db.execute("SELECT id FROM videos WHERE path=?", (str(path),)).fetchone()[0]
        db.execute("UPDATE videos SET queue_order=? WHERE id=?", (time.time_ns() // 1000, video_id))
    WORK.put(("scan", video_id))
    event(f"检测任务 {video_id} 已加入队列")
    return video_id


def reorder_scan(video_id, direction):
    if direction not in ('up', 'down'):
        raise ValueError('队列方向无效')
    with LOCK, WORK.mutex:
        scans = [(i, item[1]) for i, item in enumerate(WORK.queue) if item[0] == 'scan']
        index = next((i for i, (_, ident) in enumerate(scans) if ident == video_id), None)
        other = None if index is None else index + (-1 if direction == 'up' else 1)
        if other is None or not 0 <= other < len(scans):
            raise ValueError('任务不在等待队列中或已到队列边界')
        first, second = scans[index][0], scans[other][0]
        with connect() as db:
            states = db.execute("SELECT id,status FROM videos WHERE id IN (?,?)", (video_id, scans[other][1])).fetchall()
            if len(states) != 2 or any(row['status'] != 'queued' for row in states):
                raise ValueError('仅能调整等待中的任务')
            ordered = [ident for _, ident in scans]
            ordered[index], ordered[other] = ordered[other], ordered[index]
            base = time.time_ns() // 1000
            db.executemany('UPDATE videos SET queue_order=? WHERE id=?', [(base + i, ident) for i, ident in enumerate(ordered)])
        WORK.queue[first], WORK.queue[second] = WORK.queue[second], WORK.queue[first]


def ffmpeg():
    with LOCK, connect() as db:
        value = settings(db)["ffmpeg"]
    if value:
        return value
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def segment_evidence(path, second):
    """Calculate per-second acoustic features and before/after medians on demand."""
    import numpy as np
    from src.asmr_audio import FEATURE_NAMES, _seconds, features_for_second
    if second < 60:
        raise ValueError("候选前不足 60 秒")
    if not EVIDENCE_LOCK.acquire(blocking=False):
        raise ValueError("另一个特征分析正在进行")
    try:
        cmd = [ffmpeg(), "-nostdin", "-v", "error", "-threads", "1", "-ss", str(second - 60), "-i", str(path), "-t", "120", "-map", "0:a:0", "-ac", "2", "-ar", "16000", "-f", "s16le", "-"]
        raw = subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120).stdout
        features = np.asarray([features_for_second(pcm) for pcm in _seconds(io.BytesIO(raw))])
        if len(features) < 120:
            raise ValueError("候选后不足 60 秒")
        before = np.median(features[:60], axis=0)
        after = np.median(features[60:120], axis=0)
        result = {name: {"before": round(float(a), 3), "after": round(float(b), 3), "delta": round(float(b-a), 3)}
                  for name, a, b in zip(FEATURE_NAMES, before, after)}
        result["timeline"] = [{"offset": index - 60, "features": [round(float(value), 3) for value in row]}
                              for index, row in enumerate(features[:120])]
        return result
    finally:
        EVIDENCE_LOCK.release()


class ScanCancelled(Exception):
    pass


def scan_progress(video_id, seconds):
    # Check control state each second, but avoid a database write for each frame.
    while True:
        with LOCK, connect() as db:
            row = db.execute("SELECT status FROM videos WHERE id=?", (video_id,)).fetchone()
            if not row or row['status'] in ('cancelled', 'cancelling'):
                raise ScanCancelled()
            if row['status'] != 'paused':
                if seconds % 5 == 0:
                    db.execute("UPDATE videos SET progress_seconds=? WHERE id=?", (seconds, video_id))
                return
        time.sleep(.5)


def worker():
    while True:
        kind, item_id = WORK.get()
        try:
            if kind == "scan":
                scan_job(item_id)
            else:
                feature_job(*item_id)
        except ScanCancelled:
            with LOCK, connect() as db:
                db.execute("UPDATE videos SET status='cancelled',updated=? WHERE id=? AND status='cancelling'", (time.time(), item_id))
                db.execute("UPDATE scan_history SET status='cancelled',finished=? WHERE video_id=? AND status='running'", (time.time(), item_id))
            event(f"检测任务 {item_id} 已取消")
        except Exception as exc:
            logging.exception("后台任务失败")
            event(f"后台{ '检测' if kind == 'scan' else '特征提取' }失败（{type(exc).__name__}），详情见服务日志")
            if kind == "scan":
                with LOCK, connect() as db:
                    detail = f"分析失败（{type(exc).__name__}），请查看服务日志"
                    db.execute("UPDATE videos SET status='failed',error=?,updated=? WHERE id=? AND status!='cancelled'", (detail, time.time(), item_id))
                    db.execute("UPDATE scan_history SET status='failed',finished=?,error=? WHERE video_id=? AND status='running'", (time.time(), detail, item_id))
            else:
                with LOCK, connect() as db:
                    db.execute("UPDATE feature_status SET status='failed',error=? WHERE segment_id=? AND revision=?", (f"提取失败（{type(exc).__name__}），请查看服务日志", *item_id))
        finally:
            WORK.task_done()


def optional_candidates(video_id, path, config, duration, seconds):
    from src.asmr_detector import DetectionError, EndNotFound, FrameExtractor, detect_end, END_COARSE_STEP
    candidates, notices = [], []
    check = lambda: scan_progress(video_id, seconds)
    if config.get('audio_start_mode') == 'stereo_balance':
        notices.append('声道平衡起点未使用特征库匹配，已跳过；请使用已确认的起点样本')
    ocr = config.get('ocr')
    if isinstance(ocr, dict) and ocr.get('enabled') is True:
        if not (ocr.get('strong_keywords') or ocr.get('weak_keywords')):
            notices.append('OCR 未配置关键词')
        elif not duration or not math.isfinite(duration) or duration <= 0:
            notices.append('OCR 需要可探测的录播时长')
        else:
            class CheckedExtractor(FrameExtractor):
                def get_frame(self, *args, **kwargs):
                    check()
                    with LOCK:
                        OCR_PROGRESS[video_id] += 1
                    return super().get_frame(*args, **kwargs)
            extractor = CheckedExtractor(str(path), ffmpeg=ffmpeg())
            extractor.ocr_profile = ocr
            with LOCK:
                OCR_PROGRESS[video_id] = 0
            try:
                coarse_step = ocr.get('coarse_step', END_COARSE_STEP)
                if isinstance(coarse_step, bool) or not isinstance(coarse_step, int) or not 5 <= coarse_step <= 600:
                    raise DetectionError('OCR 粗扫间隔无效')
                end = detect_end(extractor, 0, duration, search_offset=0, coarse_step=coarse_step)
                if 0 <= end < duration:
                    candidates.append((end, min(end + 1, duration), 'ocr_end', 'OCR 结束画面候选，未经校准，需人工复核'))
            except EndNotFound:
                notices.append('OCR 未发现结束画面')
            except (DetectionError, ImportError, OSError):
                logging.exception('OCR 候选检测失败')
                notices.append('OCR 检测失败或依赖不可用，请查看服务日志')
            finally:
                with LOCK:
                    OCR_PROGRESS.pop(video_id, None)
    return candidates, notices


def scan_job(video_id):
    import numpy as np
    from src.asmr_boundary import rank_candidates
    from src.asmr_report import scan
    from src.asmr_matching import programme_windows
    from src.asmr_segments import merge_programmes
    scan_progress(video_id, 0)
    with LOCK, connect() as db:
        video, path = safe_video(db, video_id)
        if video['status'] not in ('queued', 'running'):
            return
        if video['status'] == 'running' and db.execute("SELECT 1 FROM scan_history WHERE video_id=? AND status='running'", (video_id,)).fetchone():
            return
        stat = path.stat()
        if stat.st_size != video['size'] or stat.st_mtime != video['mtime'] or time.time() - stat.st_mtime < 120:
            raise ValueError('录播已变化或仍在写入，请重新提交')
        reference = db.execute("SELECT s.features,s.label,s.review,v.id video_id FROM segments s JOIN videos v ON v.id=s.video_id WHERE v.profile_id=? AND v.id != ? AND s.kind != 'ocr_end' AND s.label IS NOT NULL AND s.label != '' AND s.features IS NOT NULL AND s.review_batch IS NULL AND s.review IN ('correct','false_positive','missed') ORDER BY s.id DESC LIMIT 3000", (video["profile_id"], video_id)).fetchall() if video["profile_id"] else []
        boundary_refs = db.execute("SELECT b.vector FROM boundary_samples b JOIN segments s ON s.id=b.segment_id JOIN videos v ON v.id=s.video_id WHERE v.profile_id=? AND v.id != ? AND s.kind != 'ocr_end' AND s.review IN ('correct','missed') ORDER BY s.id DESC LIMIT 100", (video["profile_id"], video_id)).fetchall() if video["profile_id"] else []
        profile = db.execute('SELECT config FROM profiles WHERE id=?', (video['profile_id'],)).fetchone() if video['profile_id'] else None
        config = json.loads(profile['config']) if profile else {}
        scan_settings = settings(db)
        db.execute("UPDATE videos SET status='running',updated=? WHERE id=?", (time.time(), video_id))
        db.execute("INSERT INTO scan_history(video_id,status,started) VALUES(?,'running',?)", (video_id, time.time()))
    from src.asmr_detector import FrameExtractor
    duration = FrameExtractor(str(path), ffmpeg=ffmpeg()).probe_duration()
    with LOCK, connect() as db:
        db.execute("UPDATE videos SET duration=? WHERE id=?", (duration if duration and math.isfinite(duration) and duration > 0 else None, video_id))
    features, _ = scan(str(path), ffmpeg(), progress=lambda seconds: scan_progress(video_id, seconds))
    scan_progress(video_id, len(features))
    boundary = [r for r in rank_candidates(features, [json.loads(r["vector"]) for r in boundary_refs])
                if r['distance'] <= scan_settings['review_threshold']] if boundary_refs else []
    extra, notices = optional_candidates(video_id, path, config, duration, len(features))
    references = []
    for row in reference:
        if row['video_id'] == video_id or not row['label'] or row['label'] == 'ASMR正式开始':
            continue
        try:
            stored = json.loads(row["features"])
            if isinstance(stored, list):
                windows = [{'features': stored}]
            elif isinstance(stored, dict) and stored.get("version") == 2:
                windows = stored.get("windows", [])
            else:
                continue
            primary = [w for w in windows if not w.get('context')]
            context = [w for w in windows if w.get('context')]
            chosen = []
            for group in (primary, context):
                count = min(len(group), MAX_REFERENCE_WINDOWS - len(chosen))
                if count:
                    chosen.extend(group[i] for i in np.linspace(0, len(group) - 1, count, dtype=int))
            for window in chosen:
                vector = window['features']
                if len(vector) == 8 and all(isinstance(x, (float, int)) and math.isfinite(x) for x in vector):
                    if not (window.get('context') and row['review'] == 'false_positive'):
                        references.append({'vector': vector, 'label': row['label'], 'review': row['review'], 'context': bool(window.get('context'))})
        except (TypeError, ValueError, KeyError):
            continue
    if not any(r['review'] in ('correct', 'missed') for r in references):
        notices.append('缺少同主播其他录播的有效正样本，未生成音频节目候选；请先人工标注并等待特征提取')
    matches = programme_windows(features, references, scan_settings['review_threshold'],
                                progress=lambda: scan_progress(video_id, len(features)))
    scan_progress(video_id, len(features))
    with LOCK, connect() as db:
        if db.execute("SELECT status FROM videos WHERE id=?", (video_id,)).fetchone()[0] in ('cancelled', 'cancelling'):
            raise ScanCancelled()
        stat = path.stat()
        if stat.st_size != video['size'] or stat.st_mtime != video['mtime']:
            raise ValueError('分析期间录播发生变化，请重新提交')
        # Re-analysis must not erase reviewed annotations.
        db.execute("DELETE FROM segments WHERE video_id=? AND source='detector' AND review='pending'", (video_id,))
        existing = db.execute("SELECT start,end,kind FROM segments WHERE video_id=? AND review != 'pending'", (video_id,)).fetchall()
        rows = []
        groups = {}
        for window in matches:
            if any(row['start'] < window['end'] and window['start'] < row['end'] for row in existing):
                continue
            barrier = sum(row['end'] <= window['start'] for row in existing)
            groups.setdefault(barrier, []).append(window)
        merged = [item for group in groups.values() for item in merge_programmes(group, scan_settings['merge_gap'])]
        for item in merged:
            start, end = item['start'], item['end']
            positive = {'label': item['label'], 'distance': item['distance']}
            distances = {'positive': positive}
            if item.get('negative_distance') is not None:
                distances['negative'] = {'label': item['label'], 'distance': item['negative_distance']}
            suggestion = json.dumps({'nearest_label': item['label'], 'distance': item['distance'],
                                     'matches': distances, 'cross_matches': distances,
                                     'parts': item['parts']}, ensure_ascii=False)
            rows.append((video_id, start, end, 'programme', suggestion))
        for item in boundary:
            start = item["seconds"]
            if any(row["kind"] == "start_boundary" and row["start"] <= start + 1 and start <= row["end"] for row in existing):
                continue
            suggestion = json.dumps({"nearest_label": "ASMR正式开始", "nearest_review": "人工确认样本", "distance": item["distance"], "example_count": item["example_count"]}, ensure_ascii=False)
            rows.append((video_id, start, start + 1, "start_boundary", suggestion))
        for start, end, kind, notice in extra:
            if not any(row['kind'] == kind and row['start'] <= end and start <= row['end'] for row in existing):
                rows.append((video_id, start, end, kind, json.dumps({'notice': notice}, ensure_ascii=False)))
        db.executemany("INSERT INTO segments(video_id,start,end,kind,suggestion) VALUES(?,?,?,?,?)", rows)
        db.execute("UPDATE videos SET status='done',error=?,updated=?,progress_seconds=? WHERE id=?", ('；'.join(notices) or None, time.time(), len(features), video_id))
        db.execute("UPDATE scan_history SET status='done',finished=?,seconds=? WHERE video_id=? AND status='running'", (time.time(), len(features), video_id))
    event(f"检测任务 {video_id} 已完成，分析 {len(features)} 秒")
    if settings_for_video_auto():
        try:
            result = emby_chapters(video_id, write=True)
            logging.info("Emby 自动写入完成：%d 个章节；%s", len(result['chapters']), result.get('refresh', ''))
        except Exception:
            logging.exception("Emby 自动写入失败，识别结果已保留")
            with LOCK, connect() as db:
                db.execute("INSERT OR REPLACE INTO emby_results VALUES(?,?,?)", (video_id, '自动写入失败，请预览并检查配置或服务日志', time.time()))


def settings_for_video_auto():
    with LOCK, connect() as db:
        return settings(db)['emby_auto']


def emby_chapters(video_id, write=False):
    from src.asmr_detector import FrameExtractor, refresh_emby_item
    from src.asmr_web_emby import chapter_candidates, write_chapters
    with LOCK, connect() as db:
        video, path = safe_video(db, video_id)
        config = settings(db)
        if video['status'] != 'done':
            raise ValueError('录播尚未完成分析')
        stat = path.stat()
        if stat.st_size != video['size'] or stat.st_mtime != video['mtime'] or time.time() - stat.st_mtime < 120:
            raise ValueError('录播已变化或仍在写入，请重新分析')
        rows = [dict(r) for r in db.execute('SELECT id,start,label,review,suggestion FROM segments WHERE video_id=?', (video_id,))]
        duration = FrameExtractor(str(path), ffmpeg=ffmpeg()).probe_duration()
        if not duration or not math.isfinite(duration) or duration <= 0:
            raise ValueError('无法确定录播时长')
        result = chapter_candidates(rows, config['emby_threshold'], duration)
        if write:
            item_id = write_chapters(config['emby_db'], str(path), result['chapters'], ffmpeg=ffmpeg())
            secrets = read_json(secret_file())
            token = secrets.get('emby_token') or os.getenv('EMBY_TOKEN', '')
            if config['emby_url'] and token:
                result['refresh'] = '刷新成功' if refresh_emby_item(item_id, config['emby_url'], token) else '数据库已写入，但 Emby 刷新失败'
            else:
                result['refresh'] = '数据库已写入，未配置 Emby 地址或 Token，未刷新'
            db.execute('INSERT OR REPLACE INTO emby_results VALUES(?,?,?)', (video_id, f"已写入 {len(result['chapters'])} 个章节；{result['refresh']}", time.time()))
        return result


def feature_job(segment_id, revision=None):
    import numpy as np
    from src.asmr_audio import _seconds, features_for_second
    from src.asmr_boundary import signature
    with LOCK, connect() as db:
        segment = db.execute("SELECT * FROM segments WHERE id=?", (segment_id,)).fetchone()
        if not segment or segment["kind"] == "ocr_end" or segment["review_batch"] is not None or segment["review"] not in ("correct", "false_positive", "missed") or (revision is not None and revision != segment["feature_revision"]):
            db.execute("UPDATE feature_status SET status='superseded' WHERE segment_id=? AND revision=?", (segment_id, revision))
            return
        revision = segment["feature_revision"]
        _, path = safe_video(db, segment["video_id"])
        start, end, review, label = segment["start"], segment["end"], segment["review"], segment["label"]
        minimum = settings(db)['feature_min_seconds']
    duration = end - start
    width = min(FEATURE_WINDOW_SECONDS, duration)
    count = min(MAX_FEATURE_WINDOWS, max(1, math.ceil(duration / FEATURE_WINDOW_SECONDS)))
    offsets = list(np.linspace(0, duration - width, count))
    if duration < minimum:
        from src.asmr_detector import FrameExtractor
        video_duration = FrameExtractor(str(path), ffmpeg=ffmpeg()).probe_duration()
        if not video_duration or not math.isfinite(video_duration) or video_duration <= 0:
            raise ValueError('无法确定录播时长，不能扩展特征采样')
        left = max(0, start - (minimum - duration) / 2)
        right = min(video_duration, end + (minimum - duration) / 2)
        left = max(0, min(left, right - minimum))
        right = min(video_duration, max(right, left + minimum))
        context_offsets = []
        for a, b in ((left, start), (end, right)):
            n = min(MAX_FEATURE_WINDOWS, int((b - a) // FEATURE_WINDOW_SECONDS))
            if n:
                context_offsets.extend(np.linspace(a - start, b - start - FEATURE_WINDOW_SECONDS, n))
        offsets.extend(context_offsets[:MAX_FEATURE_WINDOWS - len(offsets)])
    with LOCK, connect() as db:
        db.execute("UPDATE feature_status SET status='running',total=? WHERE segment_id=? AND revision=?", (len(offsets), segment_id, revision))
    windows = []
    for index, offset in enumerate(offsets):
        window_width = width if index < count else FEATURE_WINDOW_SECONDS
        cmd = [ffmpeg(), "-nostdin", "-v", "error", "-threads", "1", "-ss", str(start + offset), "-i", str(path), "-t", str(window_width), "-map", "0:a:0", "-ac", "2", "-ar", "16000", "-f", "s16le", "-"]
        raw = subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60).stdout
        pcm = np.frombuffer(raw, dtype="<i2")
        if len(pcm) < 2:
            raise ValueError("标注范围内没有音频")
        pcm = pcm[:len(pcm) - len(pcm) % 2].reshape(-1, 2)
        vectors = []
        for i in range(0, len(pcm), 16000):
            frame = pcm[i:i + 16000]
            if len(frame) < 16000:
                frame = np.pad(frame, ((0, 16000 - len(frame)), (0, 0)))
            vectors.append(features_for_second(frame))
        windows.append({"offset": round(float(offset), 3), "duration": round(window_width, 3),
                         "context": index >= count, "features": np.mean(vectors, axis=0).tolist()})
        with LOCK, connect() as db:
            db.execute("UPDATE feature_status SET completed=? WHERE segment_id=? AND revision=?", (len(windows), segment_id, revision))
    vector = json.dumps({"version": 2, "segment_seconds": duration, "window_seconds": FEATURE_WINDOW_SECONDS,
                         "windows": windows}, allow_nan=False)
    boundary_vector = None
    if label == "ASMR正式开始" and review in ("correct", "missed") and start >= 60:
        cmd = [ffmpeg(), "-nostdin", "-v", "error", "-threads", "1", "-ss", str(start - 60), "-i", str(path), "-t", "120", "-map", "0:a:0", "-ac", "2", "-ar", "16000", "-f", "s16le", "-"]
        raw = subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120).stdout
        import io
        context = np.asarray([features_for_second(pcm) for pcm in _seconds(io.BytesIO(raw))])
        if len(context) >= 120:
            result = signature(context, 60)
            if result is not None:
                boundary_vector = json.dumps(result.tolist(), allow_nan=False)
    with LOCK, connect() as db:
        updated = db.execute("UPDATE segments SET features=? WHERE id=? AND start=? AND end=? AND review=? AND label=? AND feature_revision=?", (vector, segment_id, start, end, review, label, revision))
        if updated.rowcount and boundary_vector is not None:
            db.execute("INSERT INTO boundary_samples(segment_id,vector) VALUES(?,?) ON CONFLICT(segment_id) DO UPDATE SET vector=excluded.vector", (segment_id, boundary_vector))
        db.execute("UPDATE feature_status SET status=? WHERE segment_id=? AND revision=?", ('done' if updated.rowcount else 'superseded', segment_id, revision))


def scheduler():
    last_day = ""
    while True:
        try:
            with LOCK, connect() as db:
                conf = settings(db)
            now = dt.datetime.now()
            run = conf["mode"] == "realtime" or (conf["mode"] == "scheduled" and now.strftime("%H:%M") == conf["schedule"] and now.strftime("%Y-%m-%d") != last_day)
            if run and conf["watch_dir"]:
                if conf["mode"] == "scheduled":
                    last_day = now.strftime("%Y-%m-%d")
                for relative in media_files(conf["watch_dir"], conf["scan_subdirectories"]):
                    try:
                        enqueue(Path(conf["watch_dir"]) / relative)
                    except (OSError, ValueError):
                        continue
        except Exception:
            logging.exception("监测扫描失败")
        time.sleep(60)


def backup_bytes():
    with LOCK, tempfile.TemporaryDirectory(dir=DATA) as temp:
        snapshot = Path(temp) / "review.db"
        with connect() as source, sqlite3.connect(snapshot) as dest:
            source.backup(dest)
        with sqlite3.connect(snapshot) as snapshot_db:
            snapshot_db.execute("DELETE FROM web_sessions")
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.write(snapshot, "review.db")
            with connect() as db:
                config = settings(db)
                validate_url(config["webdav_url"], ("https",))
                validate_url(config["emby_url"], ("http", "https"))
                archive.writestr("settings.json", json.dumps(config, ensure_ascii=False))
            archive.writestr("manifest.json", json.dumps({"format": 2, "note": "Contains private local metadata and annotations; no credentials or audio."}))
        return output.getvalue()


def restore(blob):
    with LOCK:
        with connect() as db:
            if db.execute("SELECT 1 FROM videos WHERE status IN ('queued','running','paused','cancelling') LIMIT 1").fetchone():
                raise ValueError("请等待检测任务结束再恢复")
            if db.execute("SELECT 1 FROM feature_status WHERE status IN ('queued','running') LIMIT 1").fetchone():
                raise ValueError("请等待特征提取结束再恢复")
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            names = set(archive.namelist())
            valid_names = ({"review.db", "manifest.json"}, {"review.db", "manifest.json", "settings.json"})
            if names not in valid_names or len(archive.infolist()) != len(names) or archive.getinfo("review.db").file_size > MAX_BODY or archive.getinfo("manifest.json").file_size > 4096 or ("settings.json" in names and archive.getinfo("settings.json").file_size > 65536):
                raise ValueError("备份格式或大小无效")
            version = json.loads(archive.read("manifest.json"))["format"]
            if version not in (1, 2) or (version == 2 and "settings.json" not in names):
                raise ValueError("备份版本不支持")
            restored_config = json.loads(archive.read("settings.json")) if version == 2 else None
            if restored_config is not None and (not isinstance(restored_config, dict) or any(not isinstance(k, str) or (not isinstance(v, bool) if k in ("scan_subdirectories", "emby_auto") else not (isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and 0 <= v <= (3600 if k == 'merge_gap' else 300 if k == 'feature_min_seconds' else 100)) if k in ('emby_threshold', 'review_threshold', 'merge_gap', 'feature_min_seconds') else not isinstance(v, str)) for k, v in restored_config.items())):
                raise ValueError("备份配置无效")
            if restored_config is not None:
                allowed = {"watch_dir", "mode", "schedule", "temp_dir", "ffmpeg", "webdav_url", "webdav_user", "emby_url", "emby_db", "scan_subdirectories", "emby_auto", "emby_threshold", "review_threshold", "merge_gap", "feature_min_seconds"}
                if set(restored_config) - allowed:
                    raise ValueError("备份配置包含未知项目")
                validate_url(restored_config.get("webdav_url", ""), ("https",))
                validate_url(restored_config.get("emby_url", ""), ("http", "https"))
            with tempfile.NamedTemporaryFile(dir=DATA, delete=False) as tmp:
                tmp.write(archive.read("review.db"))
                tempname = tmp.name
        try:
            with sqlite3.connect(f"file:{tempname}?mode=ro", uri=True) as candidate:
                if candidate.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("备份数据库损坏")
                for table in ("settings", "profiles", "videos", "segments"):
                    candidate.execute(f"SELECT * FROM {table} LIMIT 0")
            with connect() as current, sqlite3.connect(DATA / "before-restore.db") as previous:
                current.backup(previous)
            with connect() as current:
                previous_config = settings(current)
            with sqlite3.connect(tempname) as source, connect() as dest:
                source.backup(dest)
                migrate_schema(dest)
                dest.execute("UPDATE videos SET status='failed',error='备份中的任务未恢复，请手动重新提交' WHERE status IN ('queued','running','paused','cancelling')")
                dest.execute("UPDATE scan_history SET status='interrupted',finished=? WHERE status='running'", (time.time(),))
                dest.execute("UPDATE feature_status SET status='failed',error='备份中的任务未恢复，请重新保存标注' WHERE status IN ('queued','running')")
                dest.execute("DELETE FROM web_sessions")
                if restored_config is None:
                    legacy = {r["key"]: r["value"] for r in dest.execute("SELECT key,value FROM settings")}
                    restored_config = {**previous_config, **legacy}
            private_json(DATA / "before-restore-settings.json", previous_config)
            # A restored schedule must not start processing unexpectedly.
            restored_config["mode"] = "manual"
            restored_config["emby_auto"] = False
            private_json(config_file(), restored_config)
        finally:
            os.unlink(tempname)


def upload_webdav(blob):
    with LOCK, connect() as db:
        config = settings(db)
        secrets = read_json(secret_file())
    url = config["webdav_url"]
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("请配置不含凭据的 HTTPS WebDAV 目录地址")
    username, password = config["webdav_user"], secrets.get("webdav_password", os.getenv("ASMR_WEBDAV_PASSWORD", ""))
    name = "asmr-backup-" + dt.datetime.now().strftime("%Y%m%d-%H%M%S") + ".zip"
    request = urllib.request.Request(url.rstrip("/") + "/" + name, data=blob, method="PUT", headers={"Content-Type": "application/zip", "If-None-Match": "*"})
    if username or password:
        token = base64.b64encode(f"{username}:{password}".encode()).decode()
        request.add_header("Authorization", "Basic " + token)
    opener = urllib.request.build_opener(NoRedirect())
    with opener.open(request, timeout=60) as response:
        if response.status not in (200, 201, 204):
            raise ValueError("WebDAV 上传失败")
    return name


def webdav_request(method, name=None):
    with LOCK, connect() as db:
        config = settings(db)
        secrets = read_json(secret_file())
    url = config['webdav_url']
    validate_url(url, ('https',))
    if not url:
        raise ValueError('请配置 HTTPS WebDAV 目录')
    if name is not None and not re.fullmatch(r'asmr-backup-\d{8}-\d{6}\.zip', name):
        raise ValueError('备份文件名无效')
    target = url.rstrip('/') + '/' + (name or '')
    headers = {'Depth': '1'} if method == 'PROPFIND' else {}
    request = urllib.request.Request(target, method=method, headers=headers)
    username, password = config['webdav_user'], secrets.get('webdav_password', os.getenv('ASMR_WEBDAV_PASSWORD', ''))
    if username or password:
        request.add_header('Authorization', 'Basic ' + base64.b64encode(f'{username}:{password}'.encode()).decode())
    with urllib.request.build_opener(NoRedirect()).open(request, timeout=60) as response:
        limit = 1024 * 1024 if method == 'PROPFIND' else MAX_BODY
        content = response.read(limit + 1)
    if len(content) > limit:
        raise ValueError('WebDAV 响应过大')
    return content


def list_webdav():
    raw = webdav_request('PROPFIND')
    text = raw.decode('utf-8-sig')
    if '<!DOCTYPE' in text.upper() or '<!ENTITY' in text.upper():
        raise ValueError('WebDAV 列表格式无效')
    root = ET.fromstring(text)
    with LOCK, connect() as db:
        base = urllib.parse.urlsplit(settings(db)['webdav_url'])
    base_path = urllib.parse.unquote(base.path).rstrip('/') + '/'
    names = set()
    for item in root.findall('{DAV:}response'):
        href = item.findtext('{DAV:}href')
        if not href:
            continue
        parsed = urllib.parse.urlsplit(urllib.parse.urljoin(base.geturl().rstrip('/') + '/', href))
        if (parsed.scheme, parsed.netloc) != (base.scheme, base.netloc) or parsed.query or parsed.fragment:
            continue
        path = urllib.parse.unquote(parsed.path)
        if path.startswith(base_path):
            name = path[len(base_path):]
            if re.fullmatch(r'asmr-backup-\d{8}-\d{6}\.zip', name):
                names.add(name)
    return sorted(names, reverse=True)[:1000]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Handler(BaseHTTPRequestHandler):
    server_version = "ASMRReview"
    
    # cookies 属性
    @property
    def cookies(self):
        """解析 Cookie 头部。"""
        cookie_header = self.headers.get("Cookie", "")
        cookies = {}
        for part in cookie_header.split(";"):
            part = part.strip()
            if "=" in part:
                key, value = part.split("=", 1)
                cookies[key.strip()] = value.strip()
        return cookies

    def log_message(self, fmt, *args):
        try:
            status = int(args[1])
        except (IndexError, TypeError, ValueError):
            logging.debug("HTTP 请求日志")
            return
        level = logging.ERROR if status >= 500 else logging.WARNING if status >= 400 else logging.DEBUG
        logging.log(level, "HTTP %d", status)

    def check_session(self):
        """检查会话认证，返回用户名或 None。"""
        session_id = self.cookies.get("auth_session")
        if not session_id:
            return None
        try:
            from . import auth as auth_mod
            with LOCK, connect() as conn:
                return auth_mod.get_session(conn, session_id)
        except Exception:
            logging.exception("会话校验失败")
            return None

    def send_data(self, code, data, content_type="application/json; charset=utf-8", extra=None):
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; media-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        if extra:
            for key, value in extra.items():
                self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def redirect(self, location):
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def check_auth(self):
        """检查认证 - API 请求需要有效会话，Web 请求需要会话或跳转登录。
        未设置密码时，Web 页面请求跳转到 /init 完成首次设置。
        
        认证方式：会话 Cookie (auth_session)。
        """
        from . import auth as auth_mod
        try:
            with connect() as conn:
                has_password = auth_mod.has_web_password(conn)
        except Exception:
            has_password = False

        url_path = urllib.parse.urlsplit(self.path).path

        # API 请求需要认证
        if url_path.startswith("/api/"):
            if not has_password:
                self.send_data(401, {"error": "尚未设置 Web 密码，请先完成初始化"})
                return False
            if self.check_session():
                return True
            self.send_data(401, {"error": "需要认证"})
            return False

        # Web 页面请求
        if not has_password:
            self.redirect("/init")
            return False

        if self.check_session():
            return True

        # 未认证，跳转登录页面
        self.redirect("/login")
        return False

    def read_body(self):
        size = int(self.headers.get("Content-Length", "0"))
        if size < 0 or size > MAX_BODY:
            raise ValueError("请求过大")
        return self.rfile.read(size)

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(url.query)
        # 认证路由（登录/初始化）无需会话即可访问
        if url.path == "/login":
            from . import auth_routes
            auth_routes.handle_login_get(self, query)
            return
        if url.path == "/init":
            from . import auth_routes
            auth_routes.handle_init_get(self, query)
            return
        if url.path == "/logout":
            from . import auth_routes
            auth_routes.handle_logout(self)
            return
        if not self.check_auth():
            return
        try:
            if url.path in ("/", "/app.js", "/style.css"):
                path = ROOT / "web" / ("index.html" if url.path == "/" else url.path[1:])
                mime = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8"}[path.suffix]
                self.send_data(200, path.read_bytes(), mime)
                return
            if url.path == "/api/backup":
                self.send_data(200, backup_bytes(), "application/zip", {"Content-Disposition": 'attachment; filename="asmr-backup.zip"'})
                return
            if url.path == "/api/webdav-list":
                self.send_data(200, {"backups": list_webdav()})
                return
            with LOCK, connect() as db:
                if url.path == "/api/state":
                    secrets = read_json(secret_file())
                    result = {"settings": settings(db), "secret_status": {"webdav_password": bool(secrets.get("webdav_password") or os.getenv("ASMR_WEBDAV_PASSWORD")), "emby_token": bool(secrets.get("emby_token") or os.getenv("EMBY_TOKEN"))}, "profiles": [dict(r) for r in db.execute("SELECT p.*, (SELECT count(*) FROM videos v JOIN segments s ON s.video_id=v.id WHERE v.profile_id=p.id AND s.kind != 'ocr_end' AND (s.features IS NOT NULL OR EXISTS (SELECT 1 FROM boundary_samples b WHERE b.segment_id=s.id))) samples FROM profiles p ORDER BY p.id")],
                              "videos": [dict(r) for r in db.execute("SELECT v.id,v.path,v.status,v.error,v.updated,v.progress_seconds,v.duration,v.queue_order,p.name profile,(SELECT count(*) FROM segments s WHERE s.video_id=v.id AND s.review='pending') pending_count,(SELECT count(*) FROM segments s WHERE s.video_id=v.id AND s.review!='pending') reviewed_count FROM videos v LEFT JOIN profiles p ON p.id=v.profile_id ORDER BY v.updated DESC")],
                              "segments": [dict(r) for r in db.execute("SELECT s.id,s.video_id,s.start,s.end,s.kind,s.review,s.label,s.note,s.source,s.suggestion,CASE WHEN s.features IS NULL THEN 0 ELSE 1 END has_features,v.path,p.name profile FROM segments s JOIN videos v ON v.id=s.video_id LEFT JOIN profiles p ON p.id=v.profile_id ORDER BY CASE s.review WHEN 'pending' THEN 0 ELSE 1 END,CASE s.kind WHEN 'start_boundary' THEN 0 ELSE 1 END,s.id LIMIT 500")],
                              "auto_emby": "实验性自动写入已开启" if settings(db)['emby_auto'] else "自动写入已关闭",
                              "emby_results": [dict(r) for r in db.execute('SELECT video_id,message,updated FROM emby_results ORDER BY updated DESC LIMIT 100')],
                              "history": [dict(r) for r in db.execute('SELECT h.*,v.path FROM scan_history h JOIN videos v ON v.id=h.video_id ORDER BY h.id DESC LIMIT 100')],
                              "features": [dict(r) for r in db.execute('SELECT f.*,v.path FROM feature_status f JOIN segments s ON s.id=f.segment_id JOIN videos v ON v.id=s.video_id ORDER BY f.rowid DESC LIMIT 100')], "events": list(EVENTS), "logs": list(SERVICE_LOGS)}
                    for video in result['videos']:
                        video['ocr_frames'] = OCR_PROGRESS.get(video['id'])
                    self.send_data(200, result)
                    return
                if url.path == "/api/segments":
                    video_id = int(query["video_id"][0])
                    page = max(0, int(query.get("page", ["0"])[0]))
                    status = query.get("status", ["pending"])[0]
                    if status not in ("pending", "reviewed", "all"):
                        raise ValueError("复核状态无效")
                    condition = {"pending": "AND s.review='pending'", "reviewed": "AND s.review!='pending'", "all": ""}[status]
                    total = db.execute(f"SELECT count(*) FROM segments s WHERE s.video_id=? {condition}", (video_id,)).fetchone()[0]
                    rows = db.execute(f"SELECT s.id,s.video_id,s.start,s.end,s.kind,s.review,s.label,s.note,s.source,s.suggestion,CASE WHEN s.features IS NULL THEN 0 ELSE 1 END has_features,v.path,p.name profile FROM segments s JOIN videos v ON v.id=s.video_id LEFT JOIN profiles p ON p.id=v.profile_id WHERE s.video_id=? {condition} ORDER BY s.start,s.id LIMIT 100 OFFSET ?", (video_id, page * 100)).fetchall()
                    self.send_data(200, {"segments": [dict(r) for r in rows], "total": total, "page": page})
                    return
                if url.path == "/api/timeline":
                    video_id = int(query["video_id"][0])
                    if not db.execute("SELECT 1 FROM videos WHERE id=?", (video_id,)).fetchone():
                        raise ValueError("录播不存在")
                    total = db.execute("SELECT count(*) FROM segments WHERE video_id=?", (video_id,)).fetchone()[0]
                    rows = db.execute("SELECT s.id,s.video_id,s.start,s.end,s.kind,s.review,s.label,s.note,s.source,s.suggestion,v.path,p.name profile FROM segments s JOIN videos v ON v.id=s.video_id LEFT JOIN profiles p ON p.id=v.profile_id WHERE s.video_id=? ORDER BY s.start,s.id LIMIT 5000", (video_id,)).fetchall()
                    self.send_data(200, {"segments": [dict(r) for r in rows], "total": total, "truncated": total > len(rows)})
                    return
                if url.path == "/api/annotations-export":
                    video_id = int(query["video_id"][0])
                    if not db.execute("SELECT 1 FROM videos WHERE id=?", (video_id,)).fetchone():
                        raise ValueError("录播不存在")
                    rows = db.execute("SELECT start,end,kind,review,label,note,source FROM segments WHERE video_id=? ORDER BY start,id", (video_id,)).fetchall()
                    self.send_data(200, {"format": 1, "video_id": video_id, "segments": [dict(r) for r in rows]}, extra={"Content-Disposition": 'attachment; filename="annotations.json"'})
                    return
                if url.path == "/api/profile-samples":
                    profile_id = int(query["profile_id"][0])
                    page = max(0, int(query.get("page", ["0"])[0]))
                    if not db.execute("SELECT 1 FROM profiles WHERE id=?", (profile_id,)).fetchone():
                        raise ValueError("主播不存在")
                    where = "v.profile_id=? AND s.kind != 'ocr_end' AND (s.features IS NOT NULL OR b.vector IS NOT NULL)"
                    total = db.execute(f"SELECT count(*) FROM segments s JOIN videos v ON v.id=s.video_id LEFT JOIN boundary_samples b ON b.segment_id=s.id WHERE {where}", (profile_id,)).fetchone()[0]
                    rows = db.execute(f"SELECT s.id,s.start,s.end,s.label,s.review,s.kind,s.features,s.feature_revision,v.path,b.vector boundary FROM segments s JOIN videos v ON v.id=s.video_id LEFT JOIN boundary_samples b ON b.segment_id=s.id WHERE {where} ORDER BY s.id DESC LIMIT 25 OFFSET ?", (profile_id, page * 25)).fetchall()
                    self.send_data(200, {"samples": [dict(r) for r in rows], "total": total, "page": page})
                    return
                if url.path == "/api/files":
                    config = settings(db)
                    root = config["watch_dir"]
                    files = [] if not root else media_files(root, config["scan_subdirectories"])
                    self.send_data(200, files)
                    return
                if url.path in ("/api/audio", "/api/evidence"):
                    segment = db.execute("SELECT * FROM segments WHERE id=?", (int(query["id"][0]),)).fetchone()
                    if not segment:
                        raise ValueError("片段不存在")
                    _, path = safe_video(db, segment["video_id"])
                    start = max(0, segment["start"] - 5)
                    duration = min(30, max(11, segment["end"] - segment["start"] + 10))
                else:
                    self.send_data(404, {"error": "不存在"})
                    return
            if url.path == "/api/evidence":
                self.send_data(200, segment_evidence(path, segment["start"]))
                return
            cmd = [ffmpeg(), "-nostdin", "-v", "error", "-ss", str(start), "-i", str(path), "-t", str(duration), "-map", "0:a:0", "-ac", "2", "-ar", "16000", "-f", "wav", "-"]
            output = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, timeout=60).stdout
            self.send_data(200, output, "audio/wav")
        except (ValueError, KeyError, OSError, subprocess.SubprocessError, sqlite3.Error, ET.ParseError) as exc:
            logging.warning("GET failed: %s", type(exc).__name__)
            self.send_data(400, {"error": "请求失败，请检查设置或服务日志"})

    def do_POST(self):
        # 认证路由（登录提交/初始化提交）无需会话或 X-ASMR-Request 头
        if self.path in ("/login", "/init"):
            try:
                body = self.read_body()
            except ValueError:
                self.send_data(400, {"error": "请求过大"})
                return
            from . import auth_routes
            if self.path == "/login":
                auth_routes.handle_login_post(self, body)
            else:
                auth_routes.handle_init_post(self, body)
            return

        if not self.check_auth():
            return
        if self.headers.get("X-ASMR-Request") != "1":
            self.send_data(403, {"error": "请求被拒绝"})
            return
        try:
            raw = self.read_body()
            if self.path == "/api/restore":
                restore(raw)
                self.send_data(200, {"ok": True})
                return
            data = json.loads(raw or b"{}")
            if not isinstance(data, dict):
                raise ValueError("数据格式错误")
            if self.path == "/api/webdav":
                name = upload_webdav(backup_bytes())
                self.send_data(200, {"ok": True, "name": name})
                return
            if self.path == "/api/webdav-restore":
                restore(webdav_request('GET', data['name']))
                event('已从 WebDAV 恢复备份，监测和自动写入已关闭')
                self.send_data(200, {"ok": True})
                return
            if self.path == "/api/task-order":
                reorder_scan(int(data['id']), data['direction'])
                self.send_data(200, {"ok": True})
                return
            if self.path == "/api/scan":
                with LOCK, connect() as db:
                    root = settings(db)["watch_dir"]
                relative = Path(data["file"])
                if not root or relative.is_absolute() or '..' in relative.parts or not relative.parts:
                    raise ValueError("文件无效")
                video_id = enqueue(Path(root) / relative, force=True)
                self.send_data(200, {"id": video_id})
                return
            if self.path == "/api/task-retry":
                with LOCK, connect() as db:
                    row, path = safe_video(db, int(data['id']))
                    if row['status'] not in ('failed', 'cancelled'):
                        raise ValueError('只有失败或已取消任务可以重试')
                    video_id = enqueue(path, force=True)
                self.send_data(200, {"id": video_id})
                return
            if self.path == "/api/task-control":
                video_id, command = int(data['id']), data['command']
                with LOCK, connect() as db:
                    row, path = safe_video(db, video_id)
                    if command == 'pause' and row['status'] in ('queued', 'running'):
                        db.execute("UPDATE videos SET status='paused' WHERE id=?", (video_id,))
                    elif command == 'resume' and row['status'] == 'paused':
                        db.execute("UPDATE videos SET status='running' WHERE id=?", (video_id,))
                    elif command == 'cancel' and row['status'] in ('queued', 'running', 'paused'):
                        db.execute("UPDATE videos SET status='cancelling',updated=? WHERE id=?", (time.time(), video_id))
                    else:
                        raise ValueError('任务状态已变化')
                self.send_data(200, {"ok": True})
                return
            if self.path in ("/api/emby-preview", "/api/emby-write"):
                result = emby_chapters(int(data['video_id']), write=self.path == '/api/emby-write')
                self.send_data(200, result)
                return
            feature_id = None
            response = {"ok": True}
            with LOCK, connect() as db:
                if self.path == "/api/settings":
                    config = settings(db)
                    mode, schedule = data.get("mode", config['mode']), data.get("schedule", config['schedule'])
                    root = data.get("watch_dir", config['watch_dir']).strip()
                    if mode not in ("manual", "realtime", "scheduled") or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", schedule):
                        raise ValueError("监测模式或时间无效")
                    if root and not Path(root).is_dir():
                        raise ValueError("录播目录不存在")
                    if 'emby_auto' in data:
                        if not isinstance(data['emby_auto'], bool):
                            raise ValueError('自动写入设置无效')
                        config['emby_auto'] = data['emby_auto']
                    for key, maximum in (('emby_threshold', 100), ('review_threshold', 100), ('merge_gap', 3600), ('feature_min_seconds', 300)):
                        if key in data:
                            value = float(data[key])
                            if not math.isfinite(value) or not 0 <= value <= maximum:
                                raise ValueError('样本距离门槛或合并间隔无效')
                            config[key] = value
                    if "scan_subdirectories" in data:
                        if not isinstance(data["scan_subdirectories"], bool):
                            raise ValueError("子目录扫描设置无效")
                        config["scan_subdirectories"] = data["scan_subdirectories"]
                    config.update({"mode": mode, "schedule": schedule, "watch_dir": str(Path(root).resolve()) if root else ""})
                    for key in ("temp_dir", "ffmpeg", "webdav_url", "webdav_user", "emby_url", "emby_db"):
                        if key in data:
                            if not isinstance(data[key], str) or len(data[key]) > 4096:
                                raise ValueError("配置格式无效")
                            config[key] = data[key].strip()
                    for key, schemes in (("webdav_url", ("https",)), ("emby_url", ("http", "https"))):
                        validate_url(config[key], schemes)
                    secrets = read_json(secret_file())
                    for key in ("webdav_password", "emby_token"):
                        if key in data and data[key]:
                            if not isinstance(data[key], str) or len(data[key]) > 4096:
                                raise ValueError("凭据无效")
                            secrets[key] = data[key]
                    if secrets:
                        private_json(secret_file(), secrets)
                    private_json(config_file(), config)
                elif self.path == "/api/profile":
                    platform, name = data.get("platform", "").strip(), data.get("name", "").strip()
                    config = data.get("config", {})
                    if not platform or not name or len(platform) > 100 or len(name) > 100 or not isinstance(config, dict):
                        raise ValueError("主播配置无效")
                    if config.get('audio_start_mode') not in (None, '', 'stereo_balance'):
                        raise ValueError('起点策略无效')
                    ocr = config.get('ocr', {})
                    if not isinstance(ocr, dict) or not isinstance(ocr.get('enabled', False), bool):
                        raise ValueError('OCR 配置无效')
                    step = ocr.get('coarse_step', 60)
                    if isinstance(step, bool) or not isinstance(step, int) or not 5 <= step <= 600:
                        raise ValueError('OCR 粗扫间隔须为 5 到 600 秒的整数')
                    for key in ('strong_keywords', 'weak_keywords'):
                        words = ocr.get(key, [])
                        if not isinstance(words, list) or len(words) > 100 or any(not isinstance(word, str) or not word.strip() or len(word) > 100 for word in words):
                            raise ValueError('OCR 关键词无效')
                    db.execute("INSERT INTO profiles(platform,name,config) VALUES(?,?,?) ON CONFLICT(platform,name) DO UPDATE SET config=excluded.config", (platform, name, json.dumps(config, ensure_ascii=False)))
                elif self.path == "/api/segment":
                    start, end = float(data["start"]), float(data["end"])
                    review, label, note = data["review"], data.get("label", "").strip(), data.get("note", "").strip()
                    if not (0 <= start < end <= 864000) or review not in ("correct", "false_positive", "uncertain", "missed") or len(label) > 100 or len(note) > 2000:
                        raise ValueError("标注无效")
                    if data.get("id"):
                        segment_id = int(data["id"])
                        row = db.execute("SELECT * FROM segments WHERE id=?", (segment_id,)).fetchone()
                        if not row:
                            raise ValueError("片段不存在")
                        db.execute("UPDATE segments SET start=?,end=?,review=?,label=?,note=?,features=CASE WHEN kind='ocr_end' THEN features ELSE NULL END,feature_revision=feature_revision+1,review_batch=NULL WHERE id=?", (start, end, review, label, note, segment_id))
                        if row['kind'] != 'ocr_end':
                            db.execute("DELETE FROM boundary_samples WHERE segment_id=?", (segment_id,))
                    else:
                        video_id = int(data["video_id"])
                        safe_video(db, video_id)
                        segment_id = db.execute("INSERT INTO segments(video_id,start,end,kind,review,label,note,source) VALUES(?,?,?,'manual',?,?,?,'manual')", (video_id, start, end, review, label, note)).lastrowid
                    if review != "uncertain" and (not data.get("id") or row['kind'] != 'ocr_end'):
                        feature_id = (segment_id, db.execute("SELECT feature_revision FROM segments WHERE id=?", (segment_id,)).fetchone()[0])
                        db.execute("INSERT INTO feature_status(segment_id,revision,status) VALUES(?,?,'queued') ON CONFLICT(segment_id) DO UPDATE SET revision=excluded.revision,status='queued',completed=0,total=0,error=NULL", feature_id)
                elif self.path == "/api/review-batch":
                    video_id, expected = int(data["video_id"]), int(data["count"])
                    db.execute("BEGIN IMMEDIATE")
                    if not db.execute("SELECT 1 FROM videos WHERE id=?", (video_id,)).fetchone():
                        raise ValueError("录播不存在")
                    count = db.execute("SELECT count(*) FROM segments WHERE video_id=? AND review='pending'", (video_id,)).fetchone()[0]
                    if count != expected or count <= 0:
                        raise ValueError("待复核数量已变化，请刷新")
                    batch = token_secrets.token_hex(16)
                    db.execute("UPDATE segments SET review='false_positive',review_batch=?,feature_revision=feature_revision+1 WHERE video_id=? AND review='pending'", (batch, video_id))
                    response = {"ok": True, "batch": batch, "count": count}
                elif self.path == "/api/review-batch-undo":
                    video_id, batch = int(data["video_id"]), data["batch"]
                    if not isinstance(batch, str) or not re.fullmatch(r"[0-9a-f]{32}", batch):
                        raise ValueError("批次无效")
                    result = db.execute("UPDATE segments SET review='pending',review_batch=NULL,feature_revision=feature_revision+1 WHERE video_id=? AND review='false_positive' AND review_batch=?", (video_id, batch))
                    response = {"ok": True, "count": result.rowcount}
                elif self.path == "/api/profile-sample-reextract":
                    segment_id, profile_id, revision = int(data['id']), int(data['profile_id']), int(data['revision'])
                    row = db.execute("SELECT s.feature_revision,s.review,s.review_batch,s.kind FROM segments s JOIN videos v ON v.id=s.video_id WHERE s.id=? AND v.profile_id=?", (segment_id, profile_id)).fetchone()
                    if not row or row['kind'] == 'ocr_end' or row['feature_revision'] != revision or row['review_batch'] is not None or row['review'] not in ('correct', 'missed', 'false_positive'):
                        raise ValueError('样本已变化或不存在，请刷新')
                    db.execute('UPDATE segments SET feature_revision=feature_revision+1 WHERE id=?', (segment_id,))
                    feature_id = (segment_id, revision + 1)
                    db.execute("INSERT INTO feature_status(segment_id,revision,status) VALUES(?,?,'queued') ON CONFLICT(segment_id) DO UPDATE SET revision=excluded.revision,status='queued',completed=0,total=0,error=NULL", feature_id)
                elif self.path == "/api/profile-sample-delete":
                    segment_id, profile_id, revision = int(data["id"]), int(data["profile_id"]), int(data["revision"])
                    row = db.execute("SELECT s.feature_revision,s.features,EXISTS(SELECT 1 FROM boundary_samples b WHERE b.segment_id=s.id) has_boundary FROM segments s JOIN videos v ON v.id=s.video_id WHERE s.id=? AND v.profile_id=?", (segment_id, profile_id)).fetchone()
                    if not row or row["feature_revision"] != revision or (row["features"] is None and not row["has_boundary"]):
                        raise ValueError("样本已变化或不存在，请刷新")
                    db.execute("UPDATE segments SET features=NULL,feature_revision=feature_revision+1 WHERE id=?", (segment_id,))
                    db.execute("DELETE FROM boundary_samples WHERE segment_id=?", (segment_id,))
                else:
                    self.send_data(404, {"error": "不存在"})
                    return
            if feature_id is not None:
                WORK.put(("feature", feature_id))
            self.send_data(200, response)
        except (ValueError, KeyError, TypeError, OSError, sqlite3.Error, zipfile.BadZipFile, urllib.error.URLError) as exc:
            logging.warning("POST failed: %s", type(exc).__name__)
            self.send_data(400, {"error": "操作失败，请检查输入、配置或服务日志"})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bind", default=os.getenv("ASMR_WEB_BIND", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("ASMR_WEB_PORT", "8787")))
    parser.add_argument("--log-level", choices=("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"), default=os.getenv("ASMR_WEB_LOG_LEVEL", "INFO").upper())
    args = parser.parse_args()
    logging.basicConfig(level=getattr(logging, args.log_level))
    logging.getLogger().addHandler(WebLogHandler())
    init()
    server = ThreadingHTTPServer((args.bind, args.port), Handler)
    threading.Thread(target=worker, daemon=True).start()
    threading.Thread(target=scheduler, daemon=True).start()
    logging.info("复核服务已启动；实验性 Emby 写入可在设置中启用")
    server.serve_forever()


if __name__ == "__main__":
    main()
