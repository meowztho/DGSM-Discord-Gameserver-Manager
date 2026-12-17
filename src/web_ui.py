from __future__ import annotations

import asyncio
import hmac
import html
import ipaddress
import json
import logging
import os
import secrets
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Awaitable, Callable, Optional
from urllib.parse import urlparse

from app_paths import runtime_base_dir
import desktop_ui as dui
import ui_runtime


_SERVER: Optional[ThreadingHTTPServer] = None
_THREAD: Optional[threading.Thread] = None
_LOOP: Optional[asyncio.AbstractEventLoop] = None
_WEB_UI_TOKEN: Optional[str] = None
_TOKEN_FILE_NAME = "web_ui_token.txt"


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    try:
        raw = str(os.getenv(name, "") or "").strip()
        return int(raw) if raw else default
    except Exception:
        return default


def _is_local_network_client(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return bool(ip.is_loopback or ip.is_private or ip.is_link_local)


def _write_token_file(path: str, token: str) -> bool:
    """Persist a generated token atomically; owner-only permissions are best-effort."""
    absolute = os.path.abspath(path)
    temp_path = f"{absolute}.{os.getpid()}.{secrets.token_hex(6)}.tmp"
    try:
        os.makedirs(os.path.dirname(absolute), exist_ok=True)
        fd = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(token)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, absolute)
        try:
            os.chmod(absolute, 0o600)
        except OSError:
            pass
        return True
    except OSError:
        logging.exception("[WEB-UI] could not persist token file to %s", absolute)
        try:
            if os.path.exists(temp_path):
                os.remove(temp_path)
        except OSError:
            pass
        return False


def _resolve_web_ui_token() -> str:
    env_token = str(os.getenv("DGSM_WEB_UI_TOKEN", "") or "").strip()
    if env_token:
        return env_token
    token = secrets.token_urlsafe(32)
    token_path = os.path.join(runtime_base_dir(), _TOKEN_FILE_NAME)
    if _write_token_file(token_path, token):
        logging.info("[WEB-UI] generated access token stored at %s", token_path)
    else:
        logging.warning("[WEB-UI] generated access token is valid for this process only")
    return token


def _header_value(headers: object, name: str) -> Optional[str]:
    if headers is None:
        return None
    getter = getattr(headers, "get", None)
    if callable(getter):
        value = getter(name)
        if value is not None:
            return str(value)
    items = getattr(headers, "items", None)
    if callable(items):
        try:
            lowered = name.lower()
            for key, value in items():
                if str(key).lower() == lowered:
                    return str(value)
        except Exception:
            return None
    return None


def _authorization_token(headers: object) -> Optional[str]:
    value = _header_value(headers, "Authorization")
    if not value:
        return None
    parts = str(value).strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token or None


def _request_authorized(headers: object, token: Optional[str] = None) -> bool:
    expected = _WEB_UI_TOKEN if token is None else token
    if not expected:
        return False
    expected_bytes = str(expected).encode("utf-8")
    candidates: list[str] = []
    auth_token = _authorization_token(headers)
    if auth_token:
        candidates.append(auth_token)
    x_token = _header_value(headers, "X-DGSM-Token")
    if x_token:
        candidates.append(x_token.strip())
    return any(
        candidate and hmac.compare_digest(expected_bytes, candidate.encode("utf-8"))
        for candidate in candidates
    )


_DEFAULT_HTTP_PORTS = {"http": 80, "https": 443}


def _is_json_content_type(value: Optional[str]) -> bool:
    """Accept only JSON bodies, so a plain HTML form or text/plain POST cannot reach a route."""
    if not value:
        return False
    media_type = str(value).split(";", 1)[0].strip().lower()
    return media_type == "application/json"


def _host_header_target(host: Optional[str]) -> Optional[tuple[str, Optional[int]]]:
    text = str(host or "").strip()
    if not text:
        return None
    try:
        parsed = urlparse(f"//{text}")
        port = parsed.port
    except ValueError:
        return None
    if not parsed.hostname or parsed.username or parsed.password:
        return None
    return parsed.hostname.lower(), port


def _origin_allowed(origin: Optional[str], host: Optional[str]) -> bool:
    """Reject cross-origin browser POSTs; a missing Origin (curl, scripts) stays allowed."""
    if origin is None or not str(origin).strip():
        return True
    text = str(origin).strip()
    if text.lower() == "null":
        return False
    try:
        parsed = urlparse(text)
        origin_port = parsed.port
    except ValueError:
        return False
    scheme = (parsed.scheme or "").lower()
    if scheme not in _DEFAULT_HTTP_PORTS:
        return False
    if not parsed.hostname or parsed.username or parsed.password:
        return False
    if parsed.path not in {"", "/"} or parsed.params or parsed.query or parsed.fragment:
        return False
    target = _host_header_target(host)
    if target is None:
        return False
    host_name, host_port = target
    default_port = _DEFAULT_HTTP_PORTS[scheme]
    if origin_port is None:
        origin_port = default_port
    if host_port is None:
        host_port = default_port
    return (parsed.hostname.lower(), origin_port) == (host_name, host_port)


def _run_async(coro: Awaitable[object], timeout: float = 360.0) -> object:
    loop = _LOOP
    if loop is None:
        raise RuntimeError("Web UI loop is not configured")
    future = asyncio.run_coroutine_threadsafe(coro, loop)
    return future.result(timeout=timeout)


def _state_payload() -> dict:
    rows = _run_async(dui.collect_servers(), timeout=15.0)
    servers = rows if isinstance(rows, list) else []
    return {
        "servers": servers,
        "metrics": dui.collect_system_metrics(servers),
        "history": [
            {
                "timestamp": str(item[0]),
                "action": str(item[1]),
                "server": str(item[2]),
                "status": str(item[3]),
                "details": str(item[4] or ""),
            }
            for item in dui.collect_history(80)
        ],
        "logs": list(ui_runtime.live_log_lines)[-260:],
        "templates": dui.list_templates(),
        "backups": dui.list_backup_files(),
    }


def _write_response(
    handler: BaseHTTPRequestHandler,
    body: bytes,
    status: int,
    content_type: str,
    cache_control: str = "no-store",
    extra_headers: Optional[dict[str, str]] = None,
) -> None:
    try:
        handler.send_response(status)
        handler.send_header("Content-Type", content_type)
        handler.send_header("Cache-Control", cache_control)
        handler.send_header("Content-Length", str(len(body)))
        for name, value in (extra_headers or {}).items():
            handler.send_header(name, value)
        handler.end_headers()
        handler.wfile.write(body)
    except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
        logging.debug("[WEB-UI] Client disconnected while response was being written")


def _json_response(
    handler: BaseHTTPRequestHandler,
    payload: object,
    status: int = 200,
    extra_headers: Optional[dict[str, str]] = None,
) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    _write_response(handler, body, status, "application/json; charset=utf-8", extra_headers=extra_headers)


def _text_response(handler: BaseHTTPRequestHandler, body: str, status: int = 200, content_type: str = "text/html") -> None:
    encoded = body.encode("utf-8")
    _write_response(handler, encoded, status, f"{content_type}; charset=utf-8")


def _read_json(handler: BaseHTTPRequestHandler) -> dict:
    try:
        length = int(handler.headers.get("Content-Length", "0") or "0")
    except ValueError:
        length = 0
    if length <= 0:
        return {}
    raw = handler.rfile.read(min(length, 1024 * 1024))
    if not raw:
        return {}
    data = json.loads(raw.decode("utf-8"))
    return data if isinstance(data, dict) else {}


async def _handle_action(data: dict) -> tuple[bool, str]:
    name = str(data.get("name", "") or "").strip()
    action = str(data.get("action", "") or "").strip().lower()
    if action in {"start", "stop", "restart", "update"}:
        return await dui.run_action(name, action)
    if action == "backup":
        return await dui.create_backup_action(name)
    if action == "restore":
        return await dui.restore_backup_action(
            name,
            str(data.get("backup_file", "") or "").strip(),
            overwrite=bool(data.get("overwrite", False)),
        )
    if action == "remove":
        return await dui.remove_server_action(name, backup_before_delete=bool(data.get("backup_first", True)))
    return False, f"Unknown action: {action}"


async def _handle_settings(data: dict) -> tuple[bool, str]:
    return await dui.save_settings(
        name=str(data.get("name", "") or "").strip(),
        executable=str(data.get("executable", "") or "").strip(),
        parameters=str(data.get("parameters", "") or "").strip(),
        auto_start=bool(data.get("auto_start", False)),
        auto_update=bool(data.get("auto_update", False)),
        auto_restart=bool(data.get("auto_restart", True)),
        restart_after_stop=bool(data.get("restart_after_stop", False)),
        stop_time=str(data.get("stop_time", "") or "").strip(),
    )


async def _handle_template(data: dict) -> tuple[bool, str]:
    return await dui.create_template_action(
        template_name=str(data.get("template_name", "") or "").strip(),
        app_id=str(data.get("app_id", "") or "").strip(),
        executable=str(data.get("executable", "") or "").strip(),
        parameters=str(data.get("parameters", "") or "").strip(),
        auto_start=bool(data.get("auto_start", False)),
        auto_update=bool(data.get("auto_update", False)),
        auto_restart=bool(data.get("auto_restart", True)),
        restart_after_stop=bool(data.get("restart_after_stop", False)),
        stop_time=str(data.get("stop_time", "") or "").strip(),
        username=str(data.get("username", "") or "").strip(),
        password=str(data.get("password", "") or "").strip(),
    )


async def _handle_wgsm_import(data: dict) -> tuple[bool, str]:
    return await dui.import_wgsm_plugin_action(
        source=str(data.get("source_url", "") or "").strip(),
        template_name=str(data.get("template_name", "") or "").strip(),
        allow_local=False,
    )


async def _handle_add_server(data: dict) -> tuple[bool, str]:
    return await dui.add_server_action(
        name=str(data.get("name", "") or "").strip(),
        template_name=str(data.get("template_name", "") or "").strip(),
        instance_id=str(data.get("instance_id", "") or "").strip(),
        start_after_install=bool(data.get("start_after_install", True)),
    )


class _WebUiHandler(BaseHTTPRequestHandler):
    server_version = "DGSMWebUI/1.0"

    def log_message(self, fmt: str, *args: object) -> None:
        logging.info("[WEB-UI] %s - %s", self.client_address[0], fmt % args)

    def _guard_local_client(self) -> bool:
        if not _env_bool("DGSM_WEB_UI_LOCAL_NETWORK_ONLY", True):
            return True
        if _is_local_network_client(str(self.client_address[0])):
            return True
        _json_response(self, {"ok": False, "message": "Forbidden: local network only"}, status=HTTPStatus.FORBIDDEN)
        return False

    def _guard_authorized(self) -> bool:
        if _request_authorized(self.headers):
            return True
        _json_response(
            self,
            {"ok": False, "message": "Unauthorized"},
            status=HTTPStatus.UNAUTHORIZED,
            extra_headers={"WWW-Authenticate": "Bearer"},
        )
        return False

    def do_GET(self) -> None:
        if not self._guard_local_client():
            return
        path = urlparse(self.path).path
        try:
            if path in {"/", "/index.html"}:
                _text_response(self, _INDEX_HTML)
                return
            if path == "/logo.png":
                logo = ui_runtime.find_logo_file()
                if logo and os.path.isfile(logo):
                    with open(logo, "rb") as handle:
                        body = handle.read()
                    _write_response(self, body, 200, "image/png", "public, max-age=3600")
                    return
                self.send_error(404)
                return
            if path == "/api/state":
                if not self._guard_authorized():
                    return
                _json_response(self, {"ok": True, "data": _state_payload()})
                return
            if path.startswith("/api/"):
                if not self._guard_authorized():
                    return
                self.send_error(404)
                return
            self.send_error(404)
        except Exception as exc:
            logging.exception("[WEB-UI] GET failed")
            _json_response(self, {"ok": False, "message": str(exc)}, status=500)

    def do_POST(self) -> None:
        if not self._guard_local_client():
            return
        if not self._guard_authorized():
            return
        if not _is_json_content_type(self.headers.get("Content-Type")):
            _json_response(
                self,
                {"ok": False, "message": "Unsupported Media Type: Content-Type application/json required"},
                status=HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
            )
            return
        if not _origin_allowed(self.headers.get("Origin"), self.headers.get("Host")):
            _json_response(
                self,
                {"ok": False, "message": "Forbidden: cross-origin request"},
                status=HTTPStatus.FORBIDDEN,
            )
            return
        path = urlparse(self.path).path
        try:
            data = _read_json(self)
            if path == "/api/action":
                ok, message = _run_async(_handle_action(data))
            elif path == "/api/settings":
                ok, message = _run_async(_handle_settings(data))
            elif path == "/api/cli":
                command = str(data.get("command", "") or "").strip()
                ui_runtime.live_log_lines.append(f"[WEB] > {html.escape(command)[:220]}")
                ok, message = _run_async(ui_runtime.run_cli_user_command(command), timeout=360.0)
            elif path == "/api/template":
                ok, message = _run_async(_handle_template(data), timeout=360.0)
            elif path == "/api/wgsm-import":
                ok, message = _run_async(_handle_wgsm_import(data), timeout=180.0)
            elif path == "/api/server":
                ok, message = _run_async(_handle_add_server(data), timeout=600.0)
            else:
                self.send_error(404)
                return
            _json_response(self, {"ok": bool(ok), "message": str(message)})
        except Exception as exc:
            logging.exception("[WEB-UI] POST failed: %s", path)
            _json_response(self, {"ok": False, "message": str(exc)}, status=500)


def start_web_ui(
    loop: asyncio.AbstractEventLoop,
    refresh_callback: Optional[Callable[[], Awaitable[None]]] = None,
) -> bool:
    global _LOOP, _SERVER, _THREAD, _WEB_UI_TOKEN
    if not _env_bool("DGSM_WEB_UI_ENABLED", False):
        logging.info("[WEB-UI] disabled via DGSM_WEB_UI_ENABLED")
        return False
    if _SERVER is not None:
        return True

    host = str(os.getenv("DGSM_WEB_UI_HOST", "127.0.0.1") or "127.0.0.1").strip()
    port = _env_int("DGSM_WEB_UI_PORT", 8765)
    if not host:
        host = "127.0.0.1"

    _LOOP = loop
    if refresh_callback is not None:
        ui_runtime.set_refresh_callback(refresh_callback)
    ui_runtime.bootstrap_log_lines()
    ui_runtime.install_live_log_handler()

    try:
        server = ThreadingHTTPServer((host, port), _WebUiHandler)
    except Exception:
        logging.exception("[WEB-UI] could not bind %s:%s", host, port)
        return False

    _WEB_UI_TOKEN = _resolve_web_ui_token()
    thread = threading.Thread(target=server.serve_forever, name="DGSM-Web-UI", daemon=True)
    _SERVER = server
    _THREAD = thread
    thread.start()
    logging.info("[WEB-UI] started on http://%s:%s", host, port)
    return True


def is_web_ui_started() -> bool:
    return bool(_SERVER is not None and _THREAD is not None and _THREAD.is_alive())


_INDEX_HTML = r"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>DGSM Web UI</title>
  <style>
    :root{--bg:#131826;--s1:#1b2235;--s2:#20283d;--s3:#252f47;--s4:#2b3652;--text:#edf2ff;--muted:#a8b4d1;--accent:#4f81ff;--accent2:#67d4ff;--ok:#3ecf8e;--warn:#ffb34a;--danger:#ff5f76;--edge:#49577a;--console:#0f1420}
    *{box-sizing:border-box} body{margin:0;background:linear-gradient(180deg,var(--s1),var(--bg));color:var(--text);font-family:Segoe UI,Arial,sans-serif;font-size:14px}
    button,input,select{font:inherit} button{border:1px solid #5a6a90;border-radius:8px;background:var(--s4);color:var(--text);font-weight:700;padding:8px 12px;cursor:pointer} button:hover{background:#344361} button:disabled{opacity:.48;cursor:not-allowed}.primary{background:var(--accent)}.danger{background:var(--danger)}.ghost{color:var(--accent2)}
    .wrap{max-width:1480px;margin:0 auto;padding:16px}.top{display:flex;align-items:center;gap:18px;background:var(--s2);border:1px solid var(--edge);border-radius:8px;padding:14px}.logo{height:92px;max-width:260px;object-fit:contain}.summary{color:var(--accent2);font-weight:700}.selected-line{color:var(--muted);text-align:right}.actions{display:flex;gap:8px;flex-wrap:wrap;margin-left:auto}
    .metrics{display:grid;grid-template-columns:repeat(6,minmax(120px,1fr));gap:10px;margin:12px 0}.metric{background:var(--s2);border:1px solid #35425f;border-radius:8px;padding:10px}.metric b{display:block;color:var(--muted);font-size:12px}.metric span{display:block;color:var(--accent2);font-weight:800;margin-top:4px}
    .grid{display:grid;grid-template-columns:minmax(420px,1fr) minmax(360px,.75fr);gap:12px}.panel,.card{background:var(--s2);border:1px solid #35425f;border-radius:8px;padding:12px}.panel h2{font-size:16px;margin:0 0 10px}.servers{display:flex;flex-direction:column;gap:10px}.card{display:grid;grid-template-columns:1fr auto;gap:10px;align-items:center}.card.selected{background:var(--s3);border-color:#6f8fd8}.name{font-weight:800}.detail,.feedback,.hint{color:var(--muted);font-size:13px}.badge{display:inline-block;border-radius:8px;padding:3px 9px;font-size:12px;font-weight:800;margin-left:8px}.running{background:#1a3b2f;color:var(--ok);border:1px solid #2f6a4f}.stopped{background:#2a3042;color:var(--muted);border:1px solid #3c4764}.updating{background:#463521;color:var(--warn);border:1px solid #7f5b2b}.failed{background:#4d2028;color:var(--danger);border:1px solid #8e3a49}.card-actions{display:flex;gap:6px;flex-wrap:wrap;justify-content:flex-end}
    .form{display:grid;gap:8px}.form label{color:var(--muted);font-size:12px;font-weight:700}.form input,.form select{width:100%;border:1px solid #57688d;border-radius:8px;background:var(--s3);color:var(--text);padding:8px}.checks{display:flex;gap:12px;flex-wrap:wrap}.checks label{display:flex;align-items:center;gap:6px;color:var(--text);font-size:13px}.tabs{display:flex;gap:8px;margin-bottom:10px}.tab{display:none}.tab.active{display:block}.log,.history{background:var(--console);color:#d3e2ff;border-radius:8px;padding:10px;min-height:220px;max-height:360px;overflow:auto;white-space:pre-wrap;font-family:Consolas,monospace;font-size:12px}.toast{position:fixed;right:16px;bottom:16px;background:var(--s3);border:1px solid var(--edge);border-radius:8px;padding:12px;max-width:520px;display:none}.toast.ok{border-color:var(--ok)}.toast.fail{border-color:var(--danger)}
    .auth{position:fixed;inset:0;background:var(--console);display:none;align-items:center;justify-content:center;z-index:30}.auth.show{display:flex}.auth-box{background:var(--s2);border:1px solid var(--edge);border-radius:8px;padding:18px;max-width:420px;width:90%}.auth-box h2{margin:0;font-size:17px}
    @media(max-width:980px){.grid{grid-template-columns:1fr}.metrics{grid-template-columns:repeat(2,1fr)}.top{align-items:flex-start;flex-direction:column}.actions{margin-left:0}.card{grid-template-columns:1fr}.card-actions{justify-content:flex-start}}
  </style>
</head>
<body>
  <div class="wrap">
    <header class="top">
      <div><img class="logo" src="/logo.png" alt="DGSM"><div id="summary" class="summary">Running 0 | Stopped 0 | Updating 0</div></div>
      <div class="actions">
        <button class="primary" data-top="start">Start</button><button class="danger" data-top="stop">Stop</button><button data-top="restart">Restart</button><button data-top="update">Update</button><button class="ghost" id="refresh">Refresh</button>
      </div>
      <div id="selectedLine" class="selected-line">Selected: -</div>
    </header>
    <section id="metrics" class="metrics"></section>
    <main class="grid">
      <section class="panel"><h2>Servers</h2><div id="servers" class="servers"></div></section>
      <aside class="panel">
        <div class="tabs"><button data-tab="settings">Settings</button><button data-tab="tools">Tools</button><button data-tab="logs">Logs</button></div>
        <div id="tab-settings" class="tab active">
          <h2>Server Settings</h2>
          <form id="settingsForm" class="form">
            <div class="hint" id="settingsName">Selected: -</div>
            <label>Executable<input name="executable"></label>
            <label>Parameters<input name="parameters"></label>
            <label>Daily stop (HH:MM)<input name="stop_time"></label>
            <div class="checks">
              <label><input type="checkbox" name="auto_start"> Auto start</label>
              <label><input type="checkbox" name="auto_restart"> Auto restart</label>
              <label><input type="checkbox" name="auto_update"> Auto update</label>
              <label><input type="checkbox" name="restart_after_stop"> Restart after stop</label>
            </div>
            <button class="primary" type="submit">Save Settings</button>
          </form>
        </div>
        <div id="tab-tools" class="tab">
          <h2>Tools / Commands</h2>
          <form id="cliForm" class="form"><label>CLI command<input name="command"></label><button type="submit">Run CLI</button></form>
          <hr>
          <form id="wgsmImportForm" class="form">
            <h2>Import WindowsGSM Plugin</h2>
            <label>HTTPS GitHub, .cs or ZIP URL<input name="source_url" type="url" required></label>
            <label>Template name (optional)<input name="template_name"></label>
            <button type="submit">Import Plugin</button>
          </form>
          <hr>
          <form id="templateForm" class="form">
            <h2>Create Template</h2>
            <label>Template name<input name="template_name"></label><label>Steam App ID<input name="app_id"></label><label>Executable<input name="executable"></label><label>Parameters<input name="parameters"></label><label>Daily stop (HH:MM)<input name="stop_time" value="05:00"></label>
            <div class="checks"><label><input type="checkbox" name="auto_start"> Auto start</label><label><input type="checkbox" name="auto_update" checked> Auto update</label><label><input type="checkbox" name="auto_restart" checked> Auto restart</label><label><input type="checkbox" name="restart_after_stop"> Restart after stop</label></div>
            <button type="submit">Create Template</button>
          </form>
          <hr>
          <form id="serverForm" class="form">
            <h2>Add Server</h2>
            <label>Server name<input name="name"></label><label>Template<select name="template_name"></select></label><label>Instance ID<input name="instance_id"></label>
            <div class="checks"><label><input type="checkbox" name="start_after_install" checked> Start after install</label></div>
            <button type="submit">Add Server</button>
          </form>
        </div>
        <div id="tab-logs" class="tab"><h2>Live Log</h2><div id="logs" class="log"></div><h2>Action History</h2><div id="history" class="history"></div></div>
      </aside>
    </main>
  </div>
  <div id="authOverlay" class="auth">
    <form id="authForm" class="form auth-box">
      <h2>Access Token Required</h2>
      <div class="hint">Enter the Web UI token from <code>web_ui_token.txt</code> or <code>DGSM_WEB_UI_TOKEN</code>.</div>
      <label>Web UI token<input id="authToken" name="token" type="password" autocomplete="off" required></label>
      <div id="authError" class="feedback"></div>
      <button class="primary" type="submit">Unlock</button>
    </form>
  </div>
  <div id="toast" class="toast"></div>
  <script>
    let state={servers:[],metrics:{},templates:[],backups:[],logs:[],history:[]};let selected=null;let busy=false;
    let authToken=sessionStorage.getItem('dgsm_web_ui_token')||'';let authPromptPromise=null;
    const $=s=>document.querySelector(s);const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    function toast(ok,msg){const t=$('#toast');t.className='toast '+(ok?'ok':'fail');t.textContent=msg;t.style.display='block';setTimeout(()=>t.style.display='none',4500)}
    function askToken(message){if(authPromptPromise)return authPromptPromise;authPromptPromise=new Promise(resolve=>{const overlay=$('#authOverlay'),form=$('#authForm'),input=$('#authToken');$('#authError').textContent=message||'';input.value='';overlay.classList.add('show');setTimeout(()=>input.focus(),0);const finish=value=>{form.removeEventListener('submit',onSubmit);overlay.classList.remove('show');authPromptPromise=null;authToken=value;if(value)sessionStorage.setItem('dgsm_web_ui_token',value);else sessionStorage.removeItem('dgsm_web_ui_token');resolve(value)};const onSubmit=e=>{e.preventDefault();finish(input.value.trim())};form.addEventListener('submit',onSubmit)});return authPromptPromise}
    async function authFetch(path,options){const opts=Object.assign({},options||{});const send=token=>{const headers=Object.assign({},(options&&options.headers)||{});if(token)headers['Authorization']='Bearer '+token;opts.headers=headers;return fetch(path,opts)};let r=await send(authToken);if(r.status!==401)return r;const token=await askToken(authToken?'Token rejected. Enter a valid Web UI token.':'Enter the Web UI token.');if(!token)return r;r=await send(token);if(r.status===401){authToken='';sessionStorage.removeItem('dgsm_web_ui_token');toast(false,'Unauthorized')}return r}
    async function api(path,data){busy=true;render();try{const r=await authFetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});const j=await r.json();toast(j.ok,j.message||'Done');await load();return j}finally{busy=false;render()}}
    async function load(){const r=await authFetch('/api/state',{cache:'no-store'});const j=await r.json();if(!j.ok)throw new Error(j.message||'State failed');state=j.data;if(!selected&&state.servers[0])selected=state.servers[0].name;if(selected&&!state.servers.some(s=>s.name===selected))selected=state.servers[0]?.name||null;render()}
    function selectedRow(){return state.servers.find(s=>s.name===selected)}
    function restText(s){const r=s&&s.rest;if(!r||!r.configured||!r.enabled)return '';if(Array.isArray(r.summary)&&r.summary.length)return 'REST API: '+r.summary.slice(0,6).map(esc).join(' | ');if(r.errors&&Object.keys(r.errors).length){const k=Object.keys(r.errors).sort()[0];return `REST API: ${esc(k)}: ${esc(r.errors[k])}`}return 'REST API: no data'}
    function resourceText(s){const r=s&&s.resources;if(!s?.running||!r||!Object.keys(r).length)return '';const human=n=>{n=Number(n||0);for(const u of ['B','KB','MB','GB','TB']){if(Math.abs(n)<1024||u==='TB')return `${n<10&&u!=='B'?n.toFixed(1):Math.round(n)}${u}`;n/=1024}};return `Resources: ${Number(r.cpu||0).toFixed(1)}% CPU | ${human(r.rss)} RAM | I/O R ${human(r.read_bps)}/s W ${human(r.write_bps)}/s`}
    function render(){const running=state.servers.filter(s=>s.state==='running').length,stopped=state.servers.filter(s=>s.state==='stopped').length,updating=state.servers.filter(s=>s.state==='updating').length;$('#summary').textContent=`Running ${running} | Stopped ${stopped} | Updating ${updating}`;const row=selectedRow();$('#selectedLine').textContent=row?`Selected: ${row.name} | ${row.status} | ${row.detail}`:'Selected: -';
      const metricLabels={dgsm:'DGSM',game_servers:'GAME SERVERS',server_io:'SERVER I/O',players:'PLAYERS',servers:'RUNNING',uptime:'DGSM UPTIME'};$('#metrics').innerHTML=Object.keys(metricLabels).map(k=>`<div class="metric"><b>${metricLabels[k]}</b><span>${esc(state.metrics[k]||'--')}</span></div>`).join('');
      $('#servers').innerHTML=state.servers.map(s=>{const run=!!s.running,b=s.state==='updating',rt=s.name===selected?restText(s):'',res=resourceText(s);return `<article class="card ${s.name===selected?'selected':''}" data-name="${esc(s.name)}"><div><span class="name">${esc(s.name)}</span><span class="badge ${esc(s.state)}">${esc(s.status)}</span><div class="detail">${esc(s.detail)}</div><div class="feedback">${esc(s.feedback||'')}</div>${res?`<div class="detail">${esc(res)}</div>`:''}${rt?`<div class="detail">${rt}</div>`:''}</div><div class="card-actions"><button class="primary" data-action="start" ${b||run||busy?'disabled':''}>Start</button><button class="danger" data-action="stop" ${b||!run||busy?'disabled':''}>Stop</button><button data-action="restart" ${b||busy?'disabled':''}>Restart</button><button data-action="update" ${b||run||busy?'disabled':''}>Update</button><button class="ghost" data-action="backup" ${b||busy?'disabled':''}>Backup</button><button data-action="restore" ${b||run||busy?'disabled':''}>Restore</button><button class="danger" data-action="remove" ${b||busy?'disabled':''}>Delete</button></div></article>`}).join('');
      const form=$('#settingsForm');$('#settingsName').textContent=row?`Selected: ${row.name}`:'Selected: -';if(row&&!form.dataset.dirty){for(const [k,v] of Object.entries(row.settings||{})){const el=form.elements[k];if(!el)continue;if(el.type==='checkbox')el.checked=!!v;else el.value=v||''}}
      {const L=$('#logs');const atB=L.scrollHeight-L.scrollTop-L.clientHeight<40;L.textContent=(state.logs||[]).join('\n');if(atB)L.scrollTop=L.scrollHeight;}$('#history').textContent=(state.history||[]).map(h=>`${h.timestamp} | ${h.action}/${h.server} | ${h.status} | ${h.details||'-'}`).join('\n');
      const select=$('#serverForm select[name=template_name]');const current=select.value;select.innerHTML=(state.templates||[]).map(t=>`<option>${esc(t)}</option>`).join('');if(current)select.value=current;
    }
    document.addEventListener('click',e=>{const tab=e.target.closest('[data-tab]');if(tab){document.querySelectorAll('.tab').forEach(x=>x.classList.remove('active'));$('#tab-'+tab.dataset.tab).classList.add('active');return}const card=e.target.closest('.card');if(card)selected=card.dataset.name;const action=e.target.closest('[data-action]')?.dataset.action||e.target.closest('[data-top]')?.dataset.top;if(action){const name=selected;if(!name)return toast(false,'Select a server first');let payload={name,action};if(action==='remove'){if(!confirm(`Remove server '${name}'?`))return;payload.backup_first=confirm('Create backup before delete?')}if(action==='restore'){const backup=prompt('Backup file:',(state.backups||[])[0]||'');if(!backup)return;payload.backup_file=backup;payload.overwrite=confirm('Replace existing files after the backup is validated?')}api('/api/action',payload);return}if(e.target.id==='refresh')load();render()});
    $('#settingsForm').addEventListener('input',e=>e.currentTarget.dataset.dirty='1');
    $('#settingsForm').addEventListener('submit',e=>{e.preventDefault();if(!selected)return toast(false,'Select a server first');const f=e.currentTarget,d=Object.fromEntries(new FormData(f).entries());for(const n of ['auto_start','auto_update','auto_restart','restart_after_stop'])d[n]=!!f.elements[n].checked;d.name=selected;delete f.dataset.dirty;api('/api/settings',d)});
    $('#cliForm').addEventListener('submit',e=>{e.preventDefault();const d=Object.fromEntries(new FormData(e.currentTarget).entries());api('/api/cli',d)});
    $('#wgsmImportForm').addEventListener('submit',e=>{e.preventDefault();const d=Object.fromEntries(new FormData(e.currentTarget).entries());api('/api/wgsm-import',d)});
    $('#templateForm').addEventListener('submit',e=>{e.preventDefault();const f=e.currentTarget,d=Object.fromEntries(new FormData(f).entries());for(const n of ['auto_start','auto_update','auto_restart','restart_after_stop'])d[n]=!!f.elements[n].checked;api('/api/template',d)});
    $('#serverForm').addEventListener('submit',e=>{e.preventDefault();const f=e.currentTarget,d=Object.fromEntries(new FormData(f).entries());d.start_after_install=!!f.elements.start_after_install.checked;api('/api/server',d)});
    async function pollLogs(){try{const r=await authFetch('/api/state',{cache:'no-store'});const j=await r.json();if(j&&j.ok&&j.data){state.logs=j.data.logs||[];state.history=j.data.history||[];const L=$('#logs');const atB=L.scrollHeight-L.scrollTop-L.clientHeight<40;L.textContent=state.logs.join('\n');if(atB)L.scrollTop=L.scrollHeight;$('#history').textContent=state.history.map(h=>`${h.timestamp} | ${h.action}/${h.server} | ${h.status} | ${h.details||'-'}`).join('\n');}}catch(e){}}
    setInterval(()=>{if(!busy)load().catch(err=>toast(false,err.message))},3000);
    setInterval(pollLogs,2000);
    load().catch(err=>toast(false,err.message));
  </script>
</body>
</html>
"""
