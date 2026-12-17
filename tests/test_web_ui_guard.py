"""Token-auth, CSRF/cross-origin guards for the local web UI, without sockets or processes."""
import asyncio
import io
import json
import logging
import os
import re
import sys
import tempfile
import threading
import unittest
from email.message import Message
from http import HTTPStatus
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import web_ui


TEST_TOKEN = "test-web-ui-token"


def _auth_headers(token=TEST_TOKEN, **extra):
    headers = {"Authorization": f"Bearer {token}"}
    headers.update(extra)
    return headers


def _make_handler(path="/api/action", headers=None, body=b"{}", method="POST", client_address=("127.0.0.1", 51234)):
    handler = object.__new__(web_ui._WebUiHandler)
    handler.path = path
    handler.headers = dict(headers or {})
    handler.rfile = io.BytesIO(body)
    handler.wfile = io.BytesIO()
    handler.client_address = client_address
    handler.requestline = f"{method} {path} HTTP/1.1"
    handler.request_version = "HTTP/1.1"
    handler.command = method
    handler.close_connection = True
    handler._headers_buffer = []
    return handler


def _parse_response(handler):
    raw = handler.wfile.getvalue()
    head, _, body = raw.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    status_line = lines[0]
    headers = {}
    for line in lines[1:]:
        if ":" in line:
            key, value = line.split(":", 1)
            headers[key.strip().lower()] = value.strip()
    return status_line, headers, body


class JsonContentTypeTests(unittest.TestCase):
    def test_accepts_application_json_with_optional_parameters(self):
        for value in (
            "application/json",
            "application/json; charset=utf-8",
            "APPLICATION/JSON;charset=UTF-8",
            " application/json ",
        ):
            with self.subTest(value=value):
                self.assertTrue(web_ui._is_json_content_type(value))

    def test_rejects_other_media_types_and_missing_values(self):
        for value in (
            "text/plain",
            "application/x-www-form-urlencoded",
            "application/jsonx",
            "text/json",
            "",
            "   ",
            None,
        ):
            with self.subTest(value=value):
                self.assertFalse(web_ui._is_json_content_type(value))


class OriginAllowedTests(unittest.TestCase):
    def test_missing_or_empty_origin_is_allowed(self):
        for origin in (None, "", "   "):
            with self.subTest(origin=origin):
                self.assertTrue(web_ui._origin_allowed(origin, "127.0.0.1:8765"))

    def test_matching_origin_and_host_are_allowed(self):
        for origin, host in (
            ("http://127.0.0.1:8765", "127.0.0.1:8765"),
            ("http://127.0.0.1:80", "127.0.0.1"),
            ("https://127.0.0.1:443", "127.0.0.1"),
            ("https://127.0.0.1:443", "127.0.0.1:443"),
            ("http://LOCALHOST:8765", "localhost:8765"),
            ("http://[::1]:8765", "[::1]:8765"),
        ):
            with self.subTest(origin=origin, host=host):
                self.assertTrue(web_ui._origin_allowed(origin, host))

    def test_foreign_or_malformed_origins_are_rejected(self):
        for origin, host in (
            ("https://evil.example", "127.0.0.1:8765"),
            ("http://127.0.0.1.evil:8765", "127.0.0.1:8765"),
            ("null", "127.0.0.1:8765"),
            ("NULL", "127.0.0.1:8765"),
            ("http://127.0.0.1:8766", "127.0.0.1:8765"),
            ("https://127.0.0.1:8765", "127.0.0.1:80"),
            ("http://127.0.0.1:8765", "127.0.0.1"),
            ("ftp://127.0.0.1:8765", "127.0.0.1:8765"),
            ("http://user@127.0.0.1:8765", "127.0.0.1:8765"),
            ("http://127.0.0.1:8765/path", "127.0.0.1:8765"),
            ("http://127.0.0.1:8765", None),
            ("http://127.0.0.1:99999", "127.0.0.1:8765"),
        ):
            with self.subTest(origin=origin, host=host):
                self.assertFalse(web_ui._origin_allowed(origin, host))


class TokenResolutionTests(unittest.TestCase):
    def test_env_token_wins_and_no_token_file_is_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"DGSM_WEB_UI_TOKEN": TEST_TOKEN}), \
                    mock.patch.object(web_ui, "runtime_base_dir", return_value=tmp), \
                    mock.patch.object(web_ui, "_write_token_file") as write_token_file:
                token = web_ui._resolve_web_ui_token()
            self.assertEqual(token, TEST_TOKEN)
            write_token_file.assert_not_called()
            self.assertEqual(os.listdir(tmp), [])

    def test_generated_token_is_persisted_atomically_and_never_logged(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(web_ui, "runtime_base_dir", return_value=tmp), \
                    mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("DGSM_WEB_UI_TOKEN", None)
                with self.assertLogs(level=logging.INFO) as logs:
                    token = web_ui._resolve_web_ui_token()
            token_path = Path(tmp) / web_ui._TOKEN_FILE_NAME
            self.assertTrue(token_path.is_file())
            self.assertEqual(token_path.read_text(encoding="utf-8"), token)
            self.assertGreaterEqual(len(token), 32)
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), [web_ui._TOKEN_FILE_NAME])
            output = "\n".join(logs.output)
            self.assertNotIn(token, output)
            self.assertIn(str(token_path), output)

    def test_generated_tokens_differ_per_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(web_ui, "runtime_base_dir", return_value=tmp), \
                    mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("DGSM_WEB_UI_TOKEN", None)
                first = web_ui._resolve_web_ui_token()
                second = web_ui._resolve_web_ui_token()
            self.assertNotEqual(first, second)
            self.assertEqual((Path(tmp) / web_ui._TOKEN_FILE_NAME).read_text(encoding="utf-8"), second)

    def test_persist_failure_logs_no_token_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(web_ui, "runtime_base_dir", return_value=tmp), \
                    mock.patch.dict(os.environ, {}, clear=False), \
                    mock.patch.object(web_ui, "_write_token_file", return_value=False):
                os.environ.pop("DGSM_WEB_UI_TOKEN", None)
                with self.assertLogs(level=logging.WARNING) as logs:
                    token = web_ui._resolve_web_ui_token()
            self.assertNotIn(token, "\n".join(logs.output))

    def test_write_token_file_replaces_atomically_without_temp_leftovers(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, web_ui._TOKEN_FILE_NAME)
            self.assertTrue(web_ui._write_token_file(path, "first-token"))
            self.assertTrue(web_ui._write_token_file(path, "second-token"))
            self.assertEqual(Path(path).read_text(encoding="utf-8"), "second-token")
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), [web_ui._TOKEN_FILE_NAME])


class RequestAuthorizedTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(web_ui, "_WEB_UI_TOKEN", TEST_TOKEN)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_accepts_bearer_scheme_case_insensitively(self):
        for value in (
            f"Bearer {TEST_TOKEN}",
            f"bearer {TEST_TOKEN}",
            f"BEARER {TEST_TOKEN}",
            f"  Bearer   {TEST_TOKEN}  ",
        ):
            with self.subTest(value=value):
                self.assertTrue(web_ui._request_authorized({"Authorization": value}))

    def test_accepts_x_dgsm_token_header_and_case_insensitive_names(self):
        self.assertTrue(web_ui._request_authorized({"X-DGSM-Token": TEST_TOKEN}))
        self.assertTrue(web_ui._request_authorized({"x-dgsm-token": TEST_TOKEN}))
        self.assertTrue(web_ui._request_authorized({"authorization": f"Bearer {TEST_TOKEN}"}))

    def test_accepts_http_message_headers(self):
        message = Message()
        message["Authorization"] = f"Bearer {TEST_TOKEN}"
        self.assertTrue(web_ui._request_authorized(message))

    def test_either_valid_header_is_accepted(self):
        headers = {"Authorization": "Bearer wrong", "X-DGSM-Token": TEST_TOKEN}
        self.assertTrue(web_ui._request_authorized(headers))

    def test_rejects_missing_empty_or_wrong_credentials(self):
        for headers in (
            None,
            {},
            {"Authorization": ""},
            {"Authorization": "Bearer "},
            {"Authorization": f"Bearer {TEST_TOKEN}-wrong"},
            {"Authorization": f"Basic {TEST_TOKEN}"},
            {"Authorization": TEST_TOKEN},
            {"X-DGSM-Token": ""},
            {"X-DGSM-Token": TEST_TOKEN + "-wrong"},
        ):
            with self.subTest(headers=headers):
                self.assertFalse(web_ui._request_authorized(headers))

    def test_missing_module_token_rejects_everything(self):
        with mock.patch.object(web_ui, "_WEB_UI_TOKEN", None):
            self.assertFalse(web_ui._request_authorized({"Authorization": f"Bearer {TEST_TOKEN}"}))
            self.assertFalse(web_ui._request_authorized({"X-DGSM-Token": TEST_TOKEN}))


class WebUiPostGuardTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(web_ui, "_WEB_UI_TOKEN", TEST_TOKEN)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _run_post(self, handler, *, guard_ok=True, run_async=None):
        """Drive do_POST with stubbed I/O; returns the response, error and body-read mocks."""
        read_json = mock.Mock(wraps=web_ui._read_json)
        with mock.patch.object(web_ui._WebUiHandler, "_guard_local_client", return_value=guard_ok), \
                mock.patch.object(web_ui._WebUiHandler, "send_error") as send_error, \
                mock.patch.object(web_ui, "_json_response") as json_response, \
                mock.patch.object(web_ui, "_read_json", read_json):
            if run_async is not None:
                with mock.patch.object(web_ui, "_run_async", new=run_async):
                    handler.do_POST()
            else:
                handler.do_POST()
        return json_response, send_error, read_json

    def test_non_json_content_type_returns_415_without_reading_body(self):
        handler = _make_handler(
            headers=_auth_headers(**{"Content-Type": "text/plain", "Host": "127.0.0.1:8765"}),
            body=b'{"name": "alpha", "action": "start"}',
        )
        json_response, send_error, read_json = self._run_post(handler)
        json_response.assert_called_once()
        call = json_response.call_args
        self.assertIs(call.args[1]["ok"], False)
        self.assertIn("application/json", call.args[1]["message"])
        self.assertEqual(call.kwargs.get("status"), HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
        read_json.assert_not_called()
        send_error.assert_not_called()

    def test_missing_content_type_returns_415(self):
        handler = _make_handler(headers=_auth_headers(Host="127.0.0.1:8765"))
        json_response, send_error, read_json = self._run_post(handler)
        self.assertEqual(json_response.call_args.kwargs.get("status"), HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
        read_json.assert_not_called()
        send_error.assert_not_called()

    def test_content_type_rejection_runs_before_origin_check(self):
        handler = _make_handler(
            headers=_auth_headers(**{
                "Content-Type": "text/plain",
                "Origin": "https://evil.example",
                "Host": "127.0.0.1:8765",
            })
        )
        json_response, send_error, read_json = self._run_post(handler)
        self.assertEqual(json_response.call_args.kwargs.get("status"), HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
        read_json.assert_not_called()
        send_error.assert_not_called()

    def test_foreign_origin_returns_403_before_route(self):
        handler = _make_handler(
            path="/api/action",
            headers=_auth_headers(**{
                "Content-Type": "application/json",
                "Origin": "https://evil.example",
                "Host": "127.0.0.1:8765",
                "Content-Length": "4",
            }),
            body=b"{}",
        )
        run_async = mock.Mock(return_value=(True, "done"))
        json_response, send_error, read_json = self._run_post(handler, run_async=run_async)
        json_response.assert_called_once()
        call = json_response.call_args
        self.assertIs(call.args[1]["ok"], False)
        self.assertEqual(call.kwargs.get("status"), HTTPStatus.FORBIDDEN)
        read_json.assert_not_called()
        run_async.assert_not_called()
        send_error.assert_not_called()

    def test_origin_null_is_rejected(self):
        handler = _make_handler(
            path="/api/action",
            headers=_auth_headers(**{
                "Content-Type": "application/json",
                "Origin": "null",
                "Host": "127.0.0.1:8765",
            }),
        )
        json_response, send_error, read_json = self._run_post(handler)
        self.assertEqual(json_response.call_args.kwargs.get("status"), HTTPStatus.FORBIDDEN)
        read_json.assert_not_called()
        send_error.assert_not_called()

    def test_host_mismatch_origin_is_rejected(self):
        handler = _make_handler(
            path="/api/action",
            headers=_auth_headers(**{
                "Content-Type": "application/json",
                "Origin": "http://127.0.0.1.evil:8765",
                "Host": "127.0.0.1:8765",
            }),
        )
        json_response, send_error, read_json = self._run_post(handler)
        self.assertEqual(json_response.call_args.kwargs.get("status"), HTTPStatus.FORBIDDEN)
        read_json.assert_not_called()
        send_error.assert_not_called()

    def test_local_client_guard_still_short_circuits_first(self):
        handler = _make_handler(
            path="/api/action",
            headers={"Origin": "https://evil.example", "Host": "127.0.0.1:8765"},
        )
        with mock.patch.object(web_ui, "_request_authorized") as authorized:
            json_response, send_error, read_json = self._run_post(handler, guard_ok=False)
        authorized.assert_not_called()
        json_response.assert_not_called()
        read_json.assert_not_called()
        send_error.assert_not_called()

    def test_json_with_matching_origin_passes_guard_to_unknown_route_404(self):
        body = b'{"name": "alpha"}'
        handler = _make_handler(
            path="/api/unknown",
            headers=_auth_headers(**{
                "Content-Type": "application/json; charset=utf-8",
                "Origin": "http://127.0.0.1:8765",
                "Host": "127.0.0.1:8765",
                "Content-Length": str(len(body)),
            }),
            body=body,
        )
        json_response, send_error, read_json = self._run_post(handler)
        send_error.assert_called_once_with(404)
        json_response.assert_not_called()
        read_json.assert_called_once_with(handler)

    def test_json_with_matching_origin_reaches_known_route(self):
        body = b'{"name": "alpha", "action": "start"}'

        def fake_run_async(coro, timeout=None):
            return asyncio.run(coro)

        handler = _make_handler(
            path="/api/action",
            headers=_auth_headers(**{
                "Content-Type": "application/json",
                "Origin": "http://127.0.0.1:8765",
                "Host": "127.0.0.1:8765",
                "Content-Length": str(len(body)),
            }),
            body=body,
        )
        with mock.patch.object(web_ui.dui, "run_action", new=mock.AsyncMock(return_value=(True, "done"))) as run_action:
            json_response, send_error, read_json = self._run_post(handler, run_async=fake_run_async)
        send_error.assert_not_called()
        run_action.assert_awaited_once_with("alpha", "start")
        json_response.assert_called_once_with(handler, {"ok": True, "message": "done"})
        read_json.assert_called_once_with(handler)

    def test_missing_origin_stays_allowed(self):
        body = b'{"name": "alpha", "action": "start"}'

        def fake_run_async(coro, timeout=None):
            return asyncio.run(coro)

        handler = _make_handler(
            path="/api/action",
            headers=_auth_headers(**{
                "Content-Type": "application/json",
                "Host": "127.0.0.1:8765",
                "Content-Length": str(len(body)),
            }),
            body=body,
        )
        with mock.patch.object(web_ui.dui, "run_action", new=mock.AsyncMock(return_value=(True, "ok"))) as run_action:
            json_response, send_error, _ = self._run_post(handler, run_async=fake_run_async)
        send_error.assert_not_called()
        run_action.assert_awaited_once_with("alpha", "start")
        json_response.assert_called_once_with(handler, {"ok": True, "message": "ok"})

    def test_get_is_unaffected_by_post_guard(self):
        handler = _make_handler(path="/api/unknown", headers=_auth_headers(), method="GET")
        with mock.patch.object(web_ui._WebUiHandler, "_guard_local_client", return_value=True), \
                mock.patch.object(web_ui._WebUiHandler, "send_error") as send_error, \
                mock.patch.object(web_ui, "_json_response") as json_response:
            handler.do_GET()
        send_error.assert_called_once_with(404)
        json_response.assert_not_called()

    def test_frontend_posts_declare_json_content_type(self):
        self.assertIsNotNone(
            re.search(r"headers:\s*\{\s*'Content-Type'\s*:\s*'application/json'\s*\}", web_ui._INDEX_HTML)
        )


class WebUiAuthGuardTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(web_ui, "_WEB_UI_TOKEN", TEST_TOKEN)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_get_api_state_without_token_returns_401_with_bearer_challenge(self):
        handler = _make_handler(path="/api/state", headers={}, method="GET")
        with mock.patch.object(web_ui, "_state_payload") as state_payload:
            handler.do_GET()
        status_line, headers, body = _parse_response(handler)
        self.assertIn("401", status_line)
        self.assertEqual(headers.get("www-authenticate"), "Bearer")
        self.assertTrue(headers.get("content-type", "").startswith("application/json"))
        self.assertEqual(json.loads(body.decode("utf-8")), {"ok": False, "message": "Unauthorized"})
        state_payload.assert_not_called()

    def test_get_api_state_with_bearer_token_returns_state(self):
        handler = _make_handler(
            path="/api/state",
            headers={"Authorization": f"Bearer {TEST_TOKEN}"},
            method="GET",
        )
        with mock.patch.object(web_ui, "_state_payload", return_value={"servers": []}):
            handler.do_GET()
        status_line, _, body = _parse_response(handler)
        self.assertIn("200", status_line)
        self.assertEqual(json.loads(body.decode("utf-8")), {"ok": True, "data": {"servers": []}})

    def test_get_api_state_with_x_dgsm_token_returns_state(self):
        handler = _make_handler(path="/api/state", headers={"X-DGSM-Token": TEST_TOKEN}, method="GET")
        with mock.patch.object(web_ui, "_state_payload", return_value={"servers": [{"name": "alpha"}]}):
            handler.do_GET()
        status_line, _, body = _parse_response(handler)
        self.assertIn("200", status_line)
        self.assertEqual(json.loads(body.decode("utf-8")), {"ok": True, "data": {"servers": [{"name": "alpha"}]}})

    def test_get_api_state_with_wrong_token_returns_401(self):
        for headers in (
            {"Authorization": "Bearer wrong-token"},
            {"X-DGSM-Token": "wrong-token"},
            {"Authorization": f"Basic {TEST_TOKEN}"},
        ):
            with self.subTest(headers=headers):
                handler = _make_handler(path="/api/state", headers=headers, method="GET")
                with mock.patch.object(web_ui, "_state_payload") as state_payload:
                    handler.do_GET()
                status_line, response_headers, body = _parse_response(handler)
                self.assertIn("401", status_line)
                self.assertEqual(response_headers.get("www-authenticate"), "Bearer")
                self.assertEqual(json.loads(body.decode("utf-8")), {"ok": False, "message": "Unauthorized"})
                state_payload.assert_not_called()

    def test_get_api_unknown_path_requires_token(self):
        handler = _make_handler(path="/api/does-not-exist", headers={}, method="GET")
        with mock.patch.object(web_ui._WebUiHandler, "send_error") as send_error:
            handler.do_GET()
        status_line, _, _ = _parse_response(handler)
        self.assertIn("401", status_line)
        send_error.assert_not_called()

    def test_public_shell_and_logo_do_not_require_token(self):
        for path in ("/", "/index.html"):
            with self.subTest(path=path):
                handler = _make_handler(path=path, headers={}, method="GET")
                handler.do_GET()
                status_line, headers, body = _parse_response(handler)
                self.assertIn("200", status_line)
                self.assertTrue(headers.get("content-type", "").startswith("text/html"))
                self.assertIn("authOverlay", body.decode("utf-8"))

        with tempfile.TemporaryDirectory() as tmp:
            logo_path = Path(tmp) / "Logo.png"
            logo_path.write_bytes(b"\x89PNG\r\n\x1a\ndummy")
            handler = _make_handler(path="/logo.png", headers={}, method="GET")
            with mock.patch.object(web_ui.ui_runtime, "find_logo_file", return_value=str(logo_path)):
                handler.do_GET()
            status_line, headers, body = _parse_response(handler)
            self.assertIn("200", status_line)
            self.assertEqual(headers.get("content-type"), "image/png")
            self.assertEqual(body, b"\x89PNG\r\n\x1a\ndummy")

    def test_post_without_token_returns_401_before_content_type_and_origin(self):
        handler = _make_handler(
            path="/api/action",
            headers={
                "Content-Type": "text/plain",
                "Origin": "https://evil.example",
                "Host": "127.0.0.1:8765",
            },
        )
        with mock.patch.object(web_ui, "_read_json") as read_json, \
                mock.patch.object(web_ui, "_run_async") as run_async:
            handler.do_POST()
        status_line, headers, body = _parse_response(handler)
        self.assertIn("401", status_line)
        self.assertEqual(headers.get("www-authenticate"), "Bearer")
        self.assertEqual(json.loads(body.decode("utf-8")), {"ok": False, "message": "Unauthorized"})
        read_json.assert_not_called()
        run_async.assert_not_called()

    def test_post_with_wrong_token_returns_401(self):
        handler = _make_handler(
            path="/api/action",
            headers={
                "Authorization": "Bearer wrong-token",
                "Content-Type": "application/json",
                "Origin": "http://127.0.0.1:8765",
                "Host": "127.0.0.1:8765",
            },
        )
        with mock.patch.object(web_ui, "_read_json") as read_json:
            handler.do_POST()
        status_line, _, body = _parse_response(handler)
        self.assertIn("401", status_line)
        self.assertEqual(json.loads(body.decode("utf-8"))["message"], "Unauthorized")
        read_json.assert_not_called()

    def test_non_local_client_guard_returns_403_before_token_auth(self):
        handler = _make_handler(
            path="/api/action",
            headers={},
            method="POST",
            client_address=("8.8.8.8", 51234),
        )
        with mock.patch.object(web_ui, "_request_authorized") as authorized, \
                mock.patch.object(web_ui, "_read_json") as read_json:
            handler.do_POST()
        status_line, _, body = _parse_response(handler)
        self.assertIn("403", status_line)
        self.assertEqual(json.loads(body.decode("utf-8")), {"ok": False, "message": "Forbidden: local network only"})
        authorized.assert_not_called()
        read_json.assert_not_called()

    def test_post_with_valid_token_still_returns_415_for_non_json(self):
        handler = _make_handler(
            path="/api/action",
            headers=_auth_headers(**{
                "Content-Type": "text/plain",
                "Origin": "http://127.0.0.1:8765",
                "Host": "127.0.0.1:8765",
            }),
        )
        with mock.patch.object(web_ui, "_read_json") as read_json:
            handler.do_POST()
        status_line, _, body = _parse_response(handler)
        self.assertIn("415", status_line)
        self.assertIn("application/json", json.loads(body.decode("utf-8"))["message"])
        read_json.assert_not_called()

    def test_post_with_valid_token_still_returns_403_for_cross_origin(self):
        handler = _make_handler(
            path="/api/action",
            headers=_auth_headers(**{
                "Content-Type": "application/json",
                "Origin": "https://evil.example",
                "Host": "127.0.0.1:8765",
            }),
        )
        with mock.patch.object(web_ui, "_read_json") as read_json:
            handler.do_POST()
        status_line, _, body = _parse_response(handler)
        self.assertIn("403", status_line)
        self.assertEqual(json.loads(body.decode("utf-8")), {"ok": False, "message": "Forbidden: cross-origin request"})
        read_json.assert_not_called()

    def test_token_is_not_echoed_in_unauthorized_response_or_handler_logs(self):
        handler = _make_handler(
            path="/api/state",
            headers={"Authorization": f"Bearer {TEST_TOKEN}-wrong"},
            method="GET",
        )
        with self.assertLogs(level=logging.INFO) as logs, \
                mock.patch.object(web_ui, "_state_payload") as state_payload:
            handler.do_GET()
        self.assertNotIn(TEST_TOKEN, handler.wfile.getvalue().decode("latin-1"))
        self.assertNotIn(TEST_TOKEN, "\n".join(logs.output))
        state_payload.assert_not_called()


class FrontendContractTests(unittest.TestCase):
    def test_frontend_prompts_for_token_and_sends_authorization_header(self):
        html = web_ui._INDEX_HTML
        for marker in ('id="authOverlay"', 'id="authForm"', 'id="authToken"', "sessionStorage", "Authorization", "Bearer "):
            with self.subTest(marker=marker):
                self.assertIn(marker, html)

    def test_all_frontend_fetches_go_through_status_handling_auth_fetch(self):
        html = web_ui._INDEX_HTML
        self.assertEqual(html.count("fetch("), 1)
        self.assertIn("return fetch(path,opts)", html)
        self.assertGreaterEqual(html.count("authFetch("), 4)
        self.assertIn("authFetch('/api/state'", html)
        self.assertIn("authFetch(path,{method:'POST'", html)
        self.assertNotIn("fetch('/api", html)

    def test_frontend_retries_once_after_401_and_clears_rejected_token(self):
        html = web_ui._INDEX_HTML
        self.assertIn("r.status!==401", html)
        self.assertIn("r.status===401", html)
        self.assertIn("sessionStorage.removeItem('dgsm_web_ui_token')", html)
        self.assertIn("askToken", html)


class WebUiPayloadTests(unittest.IsolatedAsyncioTestCase):
    def test_state_payload_collects_runtime_data(self):
        rows = [{"name": "alpha", "state": "running"}]

        def fake_run_async(coro, timeout=None):
            coro.close()
            return rows

        with mock.patch.object(web_ui, "_run_async", side_effect=fake_run_async) as run_async, \
                mock.patch.object(web_ui.dui, "collect_system_metrics", return_value={"servers": "1 / 1"}) as metrics, \
                mock.patch.object(web_ui.dui, "collect_history", return_value=[(1, "start", "alpha", "success", "detail")]), \
                mock.patch.object(web_ui.dui, "list_templates", return_value=["Template A"]), \
                mock.patch.object(web_ui.dui, "list_backup_files", return_value=["alpha.zip"]), \
                mock.patch.object(web_ui.ui_runtime, "live_log_lines", ["line one"]):
            payload = web_ui._state_payload()
        run_async.assert_called_once()
        self.assertEqual(rows, payload["servers"])
        metrics.assert_called_once_with(rows)
        self.assertEqual([{
            "timestamp": "1", "action": "start", "server": "alpha", "status": "success", "details": "detail",
        }], payload["history"])
        self.assertEqual(["line one"], payload["logs"])
        self.assertEqual(["Template A"], payload["templates"])
        self.assertEqual(["alpha.zip"], payload["backups"])

    async def test_handle_settings_forwards_all_fields(self):
        save = mock.AsyncMock(return_value=(True, "saved"))
        data = {
            "name": " alpha ", "executable": " C:/server.exe ", "parameters": " -log ",
            "auto_start": True, "auto_update": True, "auto_restart": False,
            "restart_after_stop": True, "stop_time": " 04:30 ",
        }
        with mock.patch.object(web_ui.dui, "save_settings", new=save):
            result = await web_ui._handle_settings(data)
        self.assertEqual((True, "saved"), result)
        save.assert_awaited_once_with(
            name="alpha", executable="C:/server.exe", parameters="-log",
            auto_start=True, auto_update=True, auto_restart=False,
            restart_after_stop=True, stop_time="04:30",
        )

    async def test_handle_template_forwards_all_fields(self):
        creator = mock.AsyncMock(return_value=(True, "created"))
        data = {
            "template_name": " MyGame ", "app_id": " 12345 ", "executable": " C:/server.exe ",
            "parameters": " -log ", "auto_start": True, "auto_update": True,
            "auto_restart": False, "restart_after_stop": True, "stop_time": " 04:30 ",
            "username": " user ", "password": " secret ",
        }
        with mock.patch.object(web_ui.dui, "create_template_action", new=creator):
            result = await web_ui._handle_template(data)
        self.assertEqual((True, "created"), result)
        creator.assert_awaited_once_with(
            template_name="MyGame", app_id="12345", executable="C:/server.exe",
            parameters="-log", auto_start=True, auto_update=True, auto_restart=False,
            restart_after_stop=True, stop_time="04:30", username="user", password="secret",
        )

    async def test_handle_wgsm_import_forces_remote_only_source(self):
        importer = mock.AsyncMock(return_value=(True, "imported"))
        with mock.patch.object(web_ui.dui, "import_wgsm_plugin_action", new=importer):
            result = await web_ui._handle_wgsm_import({
                "source_url": " https://example.com/plugin.cs ",
                "template_name": " MyGame ",
                "allow_local": True,
            })
        self.assertEqual((True, "imported"), result)
        importer.assert_awaited_once_with(
            source="https://example.com/plugin.cs", template_name="MyGame", allow_local=False,
        )


class WebUiAsyncBridgeTests(unittest.TestCase):
    def test_run_async_requires_configured_loop(self):
        async def probe():
            return "never"

        coro = probe()
        try:
            with mock.patch.object(web_ui, "_LOOP", None):
                with self.assertRaisesRegex(RuntimeError, "not configured"):
                    web_ui._run_async(coro)
        finally:
            coro.close()

    def test_run_async_returns_result_from_configured_loop(self):
        loop = asyncio.new_event_loop()
        ready = threading.Event()

        def runner():
            asyncio.set_event_loop(loop)
            ready.set()
            loop.run_forever()

        thread = threading.Thread(target=runner, daemon=True)
        thread.start()
        try:
            self.assertTrue(ready.wait(5.0), "event loop thread did not start")

            async def probe():
                await asyncio.sleep(0)
                return "value"

            with mock.patch.object(web_ui, "_LOOP", loop):
                self.assertEqual("value", web_ui._run_async(probe(), timeout=5.0))
        finally:
            loop.call_soon_threadsafe(loop.stop)
            thread.join(5.0)
            loop.close()


if __name__ == "__main__":
    unittest.main()
