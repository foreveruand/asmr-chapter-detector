#!/usr/bin/env python3
"""安装 Web 复核服务到当前用户的 systemd，安装后不自动启动。"""
import os
from pathlib import Path
import shutil
import subprocess


def systemd_quote(value):
    return '"' + str(value).replace('%', '%%').replace('\\', '\\\\').replace('"', '\\"') + '"'


def main():
    root = Path(__file__).resolve().parent
    if any(char in str(root) for char in "\r\n"):
        raise SystemExit("项目路径不能包含换行符")
    uv = shutil.which("uv")
    systemctl = shutil.which("systemctl")
    if not uv or not systemctl:
        raise SystemExit("需要先安装 uv 和 systemctl，并确保它们在 PATH 中")
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    unit = config / "systemd/user/asmr-web.service"
    unit.parent.mkdir(parents=True, exist_ok=True)
    content = f'''[Unit]
Description=ASMR review web service
After=network.target

[Service]
Type=simple
WorkingDirectory={str(root).replace('%', '%%')}
EnvironmentFile={str(root / '.env').replace('%', '%%')}
ExecStart={systemd_quote(uv)} run --no-sync python -m src.asmr_web
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
'''
    try:
        with unit.open("x", encoding="utf-8") as stream:
            stream.write(content)
    except FileExistsError:
        raise SystemExit(f"服务文件已存在，不会覆盖：{unit}")
    subprocess.run([systemctl, "--user", "daemon-reload"], check=True)
    subprocess.run([systemctl, "--user", "enable", "asmr-web.service"], check=True)
    print("服务已安装并设为用户会话自启动，尚未启动。请先执行 uv sync 并配置 .env。")
    print("启动：systemctl --user start asmr-web.service")


if __name__ == "__main__":
    main()
