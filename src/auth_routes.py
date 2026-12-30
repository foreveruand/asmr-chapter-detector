"""Web 认证路由 - 登录、初始化、注销（HTTP 服务器版本）。

这些处理函数由 asmr_web.Handler 的 do_GET/do_POST 在确认路径匹配后调用，
不依赖 handler.path 自行判断路由，避免查询字符串导致的匹配问题。
"""
from __future__ import annotations

import html
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, quote

from . import auth as auth_mod
from . import asmr_web

# 登录页面样式
LOGIN_CSS = """
:root{color-scheme:dark;--bg:#0f1115;--panel:#171a21;--line:#262b36;--txt:#e8eaf0;--dim:#9aa3b2;--acc:#e8833a}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--txt);font:14px/1.55 -apple-system,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif;display:flex;align-items:center;justify-content:center;min-height:100vh}
.login-box{width:min(400px,90vw);background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:32px;box-shadow:0 24px 70px rgba(0,0,0,.6)}
.login-box h2{text-align:center;margin:0 0 24px;font-size:24px;color:var(--acc)}
.form-group{margin-bottom:18px}label{display:block;margin-bottom:8px;color:var(--dim)}input{width:100%;background:#0d0f13;border:1px solid var(--line);border-radius:8px;padding:10px;color:var(--txt);font-size:14px}
input:focus{border-color:var(--acc);outline:none}button{width:100%;background:var(--acc);color:#14100c;border:none;border-radius:8px;padding:12px;font-weight:600;cursor:pointer;font-size:15px;margin-top:8px}
button:hover{filter:brightness(1.08)}button.secondary{background:transparent;border:1px solid var(--line);color:var(--dim)}
button.secondary:hover{color:var(--txt)}
.alert-box{background:#2a1414;border:1px solid #5c2323;color:#f0c0c0;padding:16px;border-radius:12px;margin-bottom:20px;font-size:13px;line-height:1.6}
.alert-box strong{color:#ffb02e;display:block;margin-bottom:6px}
.error-msg{background:#2a1414;border:1px solid #5c2323;color:#f0c0c0;padding:10px;border-radius:8px;margin-bottom:16px;font-size:13px}
.msg-box{background:#142a1c;border:1px solid #235c38;color:#c0f0cf;padding:10px;border-radius:8px;margin-bottom:16px;font-size:13px}
.form-actions{display:flex;gap:8px;margin-top:16px}
"""

LOGIN_PAGE_TEMPLATE = """<!doctype html><html lang='zh'><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><title>{title} · ASMR Review</title><style>{css}</style><div class='login-box'><h2>ASMR 复核中心</h2>{error}{body}</div>"""


def _send_html(handler: BaseHTTPRequestHandler, html_output: str, status: int = 200,
               set_cookie: str | None = None) -> None:
    data = html_output.encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "text/html; charset=utf-8")
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("X-Frame-Options", "DENY")
    handler.send_header("Referrer-Policy", "no-referrer")
    if set_cookie:
        handler.send_header("Set-Cookie", set_cookie)
    handler.end_headers()
    handler.wfile.write(data)


def _redirect(handler: BaseHTTPRequestHandler, location: str, set_cookie: str | None = None) -> None:
    handler.send_response(303)
    handler.send_header("Location", location)
    handler.send_header("Cache-Control", "no-store")
    if set_cookie:
        handler.send_header("Set-Cookie", set_cookie)
    handler.end_headers()


def handle_login_get(handler: BaseHTTPRequestHandler, query: dict) -> None:
    """渲染登录页面。"""
    error_html = ""
    if "error" in query:
        error = query.get("error", [""])[0]
        error_html = f"<div class='error-msg'>{html.escape(error)}</div>"
    elif "msg" in query:
        msg = query.get("msg", [""])[0]
        error_html = f"<div class='msg-box'>{html.escape(msg)}</div>"

    body = ("<form method='post' action='/login'>"
            "<div class='form-group'><label>用户名</label>"
            "<input name='username' value='admin' required autofocus></div>"
            "<div class='form-group'><label>密码</label>"
            "<input type='password' name='password' required></div>"
            "<button type='submit'>登录</button></form>")

    html_output = LOGIN_PAGE_TEMPLATE.format(title="登录", css=LOGIN_CSS, error=error_html, body=body)
    _send_html(handler, html_output)


def handle_login_post(handler: BaseHTTPRequestHandler, body: bytes) -> None:
    """处理登录提交。"""
    try:
        form_data = parse_qs(body.decode("utf-8"), max_num_fields=10)
        username = (form_data.get("username", [""])[0] or "").strip()
        password = form_data.get("password", [""])[0]

        c = asmr_web.connect()
        if not auth_mod.has_web_password(c):
            _redirect(handler, "/init")
            return
        if username != "admin" or not auth_mod.verify_web_password(c, password):
            _redirect(handler, "/login?error=" + quote("用户名或密码错误"))
            return

        auth_mod.clean_expired_sessions(c)
        session_id = auth_mod.create_session(c, username)
        cookie = f"auth_session={session_id}; Max-Age={30 * 24 * 60 * 60}; Path=/; HttpOnly; SameSite=Lax"
        _redirect(handler, "/", set_cookie=cookie)
    except Exception as exc:
        logging_msg = f"登录失败：{type(exc).__name__}"
        _redirect(handler, "/login?error=" + quote(logging_msg))


def handle_init_get(handler: BaseHTTPRequestHandler, query: dict) -> None:
    """渲染首次设置页面；密码已设置后关闭该入口，修改密码需走已认证功能。"""
    c = asmr_web.connect()
    if auth_mod.has_web_password(c):
        _redirect(handler, "/")
        return

    error_html = ""
    if "error" in query:
        error = query.get("error", [""])[0]
        error_html = f"<div class='error-msg'>{html.escape(error)}</div>"

    body = ("<div class='alert-box'><strong>首次启动提醒</strong>"
            "系统初次运行，请设置管理员密码。密码将用于保护 Web 界面访问。</div>"
            "<form method='post' action='/init'>"
            "<div class='form-group'><label>密码（至少 6 位）</label>"
            "<input type='password' name='password' required autofocus></div>"
            "<div class='form-group'><label>确认密码</label>"
            "<input type='password' name='password_confirm' required></div>"
            "<button type='submit'>保存设置</button></form>")

    html_output = LOGIN_PAGE_TEMPLATE.format(title="首次设置", css=LOGIN_CSS, error=error_html, body=body)
    _send_html(handler, html_output)


def handle_init_post(handler: BaseHTTPRequestHandler, body: bytes) -> None:
    """处理首次设置提交；密码只能设置一次。"""
    try:
        c = asmr_web.connect()
        if auth_mod.has_web_password(c):
            _redirect(handler, "/login")
            return
        form_data = parse_qs(body.decode("utf-8"), max_num_fields=10)
        password = form_data.get("password", [""])[0]
        password_confirm = form_data.get("password_confirm", [""])[0]

        if password != password_confirm:
            _redirect(handler, "/init?error=" + quote("两次输入的密码不一致"))
            return
        if len(password) < 6:
            _redirect(handler, "/init?error=" + quote("密码至少需要 6 个字符"))
            return

        auth_mod.set_web_password(c, password)
        _redirect(handler, "/login?msg=" + quote("密码已保存，请重新登录"))
    except Exception as exc:
        _redirect(handler, "/init?error=" + quote(f"保存失败：{type(exc).__name__}"))


def handle_logout(handler: BaseHTTPRequestHandler) -> None:
    """处理注销，清除会话并跳转登录页。"""
    session_id = handler.cookies.get("auth_session")
    if session_id:
        c = asmr_web.connect()
        auth_mod.invalidate_session(c, session_id)

    cookie = "auth_session=; Max-Age=0; Path=/; HttpOnly; SameSite=Lax"
    _redirect(handler, "/login", set_cookie=cookie)
