"""Web UI 认证系统 - 自定义登录页面和会话管理."""
from __future__ import annotations

import secrets
import sqlite3
from datetime import datetime, timedelta, timezone


def hash_password(password: str) -> str:
    """使用标准库的 pbkdf2 哈希密码."""
    import hashlib
    salt = secrets.token_hex(16)
    key = hashlib.pbkdf2_hmac('sha256', password.encode(), 
                              bytes.fromhex(salt), 100000)
    return f"pbkdf2:sha256:{salt}:{key.hex()}"


def verify_password(hashed: str, password: str) -> bool:
    """验证密码是否匹配."""
    import hashlib
    try:
        parts = hashed.split(":")
        if len(parts) != 4 or parts[0] != "pbkdf2" or parts[1] != "sha256":
            return False
        salt = bytes.fromhex(parts[2])
        stored_key = bytes.fromhex(parts[3])
        key = hashlib.pbkdf2_hmac('sha256', password.encode(), salt, 100000)
        return secrets.compare_digest(key, stored_key)
    except Exception:
        return False


def create_session(conn: sqlite3.Connection, username: str) -> str:
    """创建登录会话，返回 session_id."""
    session_id = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    expires_at = (now + timedelta(days=30)).isoformat(timespec="seconds")
    
    conn.execute("""
        INSERT INTO web_sessions (session_id, username, created_at, expires_at)
        VALUES (?, ?, ?, ?)
    """, (session_id, username, now.isoformat(timespec="seconds"), expires_at))
    conn.commit()
    return session_id


def get_session(conn: sqlite3.Connection, session_id: str) -> str | None:
    """获取有效的会话用户名，过期返回 None."""
    now = datetime.now(timezone.utc)
    row = conn.execute("""
        SELECT username FROM web_sessions
        WHERE session_id = ? AND expires_at > ?
    """, (session_id, now.isoformat(timespec="seconds"))).fetchone()
    return row["username"] if row else None


def invalidate_session(conn: sqlite3.Connection, session_id: str) -> None:
    """注销会话."""
    conn.execute("DELETE FROM web_sessions WHERE session_id = ?", (session_id,))
    conn.commit()


def clean_expired_sessions(conn: sqlite3.Connection) -> None:
    """清理过期的会话（可定期运行）。"""
    now = datetime.now(timezone.utc)
    conn.execute("DELETE FROM web_sessions WHERE expires_at <= ?",
                (now.isoformat(timespec="seconds"),))
    conn.commit()


def set_web_password(conn: sqlite3.Connection, password: str) -> None:
    """设置 Web 界面密码，哈希存入本地 secrets.json（0600，不随备份导出）。"""
    from . import asmr_web
    hashed = hash_password(password)
    secrets_data = asmr_web.read_json(asmr_web.secret_file())
    secrets_data['web_password_hash'] = hashed
    asmr_web.private_json(asmr_web.secret_file(), secrets_data)


def verify_web_password(conn: sqlite3.Connection, password: str) -> bool:
    """验证 Web 界面密码."""
    from . import asmr_web
    secrets_data = asmr_web.read_json(asmr_web.secret_file())
    hashed = secrets_data.get('web_password_hash')
    if not hashed:
        return False
    return verify_password(hashed, password)


def has_web_password(conn: sqlite3.Connection) -> bool:
    """检查是否已设置密码."""
    from . import asmr_web
    secrets_data = asmr_web.read_json(asmr_web.secret_file())
    return bool(secrets_data.get('web_password_hash'))
