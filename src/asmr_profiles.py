"""Per-broadcaster settings, selected from the recorder's filename format."""
from __future__ import annotations

import json
import re
from pathlib import Path


def load_profile(video: str, config_path: str | None) -> dict:
    if not config_path:
        return {}
    with open(config_path, encoding="utf-8") as stream:
        config = json.load(stream)
    if not isinstance(config, dict) or not isinstance(config.get("profiles", []), list):
        raise ValueError("主播配置必须是包含 profiles 数组的对象")
    match = re.match(r"^\[[^\]]+\]\[([^\]]+)\]\[([^\]]+)\]", Path(video).name)
    if not match:
        return {}
    found = []
    for profile in config["profiles"]:
        if not isinstance(profile, dict):
            raise ValueError("主播配置条目必须是对象")
        if profile.get("platform") == match[1] and profile.get("name") == match[2]:
            found.append(profile)
    if len(found) > 1:
        raise ValueError("主播配置重复")
    if not found:
        return {}
    profile = found[0]
    if profile.get("audio_start_mode") not in (None, "stereo_balance"):
        raise ValueError("不支持的 audio_start_mode")
    ocr = profile.get("ocr", {})
    if not isinstance(ocr, dict):
        raise ValueError("ocr 配置必须是对象")
    for key in ("strong_keywords", "weak_keywords"):
        if key in ocr and (not isinstance(ocr[key], list) or
                           any(not isinstance(x, str) or not x.strip() for x in ocr[key])):
            raise ValueError(f"{key} 必须是非空字符串数组")
    if "dark_screen" in ocr and not isinstance(ocr["dark_screen"], bool):
        raise ValueError("dark_screen 必须是布尔值")
    return profile
