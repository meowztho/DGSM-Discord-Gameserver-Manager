"""Shared UI runtime tests: decoupling, live log, refresh hook, CLI bridge, bot.log path."""
import ast
import asyncio
import logging
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))

import desktop_ui
import ui_runtime
import web_ui


class DecouplingStaticTests(unittest.TestCase):
    def test_web_ui_has_no_private_desktop_attribute_access(self):
        source = (SRC / "web_ui.py").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"\b(?:dui|desktop_ui)\._", source))
        tree = ast.parse(source, filename="web_ui.py")
        desktop_names = {"dui", "desktop_ui"}
        offenders = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr.startswith("_"):
                value = node.value
                if isinstance(value, ast.Name) and value.id in desktop_names:
                    offenders.append(f"{value.id}.{node.attr}@{node.lineno}")
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "getattr"
                and len(node.args) >= 2
                and isinstance(node.args[0], ast.Name)
                and node.args[0].id in desktop_names
                and isinstance(node.args[1], ast.Constant)
                and isinstance(node.args[1].value, str)
                and node.args[1].value.startswith("_")
            ):
                offenders.append(f"getattr({node.args[0].id}, {node.args[1].value!r})@{node.lineno}")
        self.assertEqual(offenders, [])
        for call in (
            "dui.run_action(",
            "dui.create_backup_action(",
            "dui.restore_backup_action(",
            "dui.remove_server_action(",
            "dui.add_server_action(",
        ):
            with self.subTest(call=call):
                self.assertIn(call, source)

    def test_web_ui_uses_shared_runtime_api(self):
        source = (SRC / "web_ui.py").read_text(encoding="utf-8")
        self.assertIn("import ui_runtime", source)
        for usage in (
            "ui_runtime.find_logo_file()",
            "ui_runtime.live_log_lines",
            "ui_runtime.run_cli_user_command(",
            "ui_runtime.set_refresh_callback(",
            "ui_runtime.bootstrap_log_lines(",
            "ui_runtime.install_live_log_handler(",
        ):
            with self.subTest(usage=usage):
                self.assertIn(usage, source)
        self.assertIs(web_ui.ui_runtime, ui_runtime)

    def test_shared_runtime_does_not_import_ui_adapters(self):
        source = (SRC / "ui_runtime.py").read_text(encoding="utf-8")
        tree = ast.parse(source, filename="ui_runtime.py")
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        self.assertNotIn("desktop_ui", imported)
        self.assertNotIn("web_ui", imported)

    def test_desktop_ui_imports_runtime_base_dir_and_shared_runtime(self):
        source = (SRC / "desktop_ui.py").read_text(encoding="utf-8")
        self.assertIn("from app_paths import runtime_base_dir", source)
        self.assertIn("import ui_runtime", source)


class SharedRuntimeIdentityTests(unittest.TestCase):
    def test_desktop_ui_private_aliases_reuse_shared_implementation(self):
        identity_pairs = {
            "_LIVE_LOG_LINES": ui_runtime.live_log_lines,
            "_find_logo_file": ui_runtime.find_logo_file,
            "_install_live_log_handler": ui_runtime.install_live_log_handler,
            "_run_cli_user_command": ui_runtime.run_cli_user_command,
            "_refresh_discord_panel": ui_runtime.refresh_discord_panel,
            "_safe_refresh_discord_panel": ui_runtime.safe_refresh_discord_panel,
            "_schedule_discord_refresh": ui_runtime.schedule_discord_refresh,
        }
        for name, expected in identity_pairs.items():
            with self.subTest(name=name):
                self.assertIs(getattr(desktop_ui, name), expected)

    def test_desktop_ui_public_aliases_match_private_adapters(self):
        aliases = {
            "collect_servers": "_collect_servers",
            "collect_system_metrics": "_collect_system_metrics",
            "collect_history": "_collect_history",
            "list_templates": "_list_templates",
            "list_backup_files": "_list_backup_files",
            "run_action": "_run_action",
            "save_settings": "_save_settings",
            "create_template_action": "_create_template_action",
            "import_wgsm_plugin_action": "_import_wgsm_plugin_action",
            "add_server_action": "_add_server_action",
            "create_backup_action": "_create_backup_action",
            "restore_backup_action": "_restore_backup_action",
            "remove_server_action": "_remove_server_action",
        }
        for public_name, private_name in aliases.items():
            with self.subTest(public_name=public_name):
                self.assertIs(getattr(desktop_ui, public_name), getattr(desktop_ui, private_name))


class LogoAndBootstrapTests(unittest.TestCase):
    def _clear_live_log(self):
        saved = list(ui_runtime.live_log_lines)
        ui_runtime.live_log_lines.clear()

        def restore():
            ui_runtime.live_log_lines.clear()
            ui_runtime.live_log_lines.extend(saved)

        self.addCleanup(restore)

    def test_find_logo_file_lookup_order_and_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src_dir = base / "src"
            docs_dir = base / "docs"
            src_dir.mkdir()
            docs_dir.mkdir()
            with mock.patch.object(ui_runtime, "__file__", str(src_dir / "ui_runtime.py")):
                self.assertIsNone(ui_runtime.find_logo_file())
                docs_logo = docs_dir / "Logo.png"
                docs_logo.write_bytes(b"docs-logo")
                self.assertTrue(os.path.samefile(ui_runtime.find_logo_file(), docs_logo))
                src_logo = src_dir / "Logo.png"
                src_logo.write_bytes(b"src-logo")
                self.assertTrue(os.path.samefile(ui_runtime.find_logo_file(), src_logo))

    def test_bootstrap_log_lines_reads_last_260_lines_from_runtime_base_dir(self):
        self._clear_live_log()
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "bot.log"
            log_path.write_text("\n".join(f"line-{i}" for i in range(300)) + "\n", encoding="utf-8")
            with mock.patch.object(ui_runtime, "runtime_base_dir", return_value=tmp):
                ui_runtime.bootstrap_log_lines()
            lines = list(ui_runtime.live_log_lines)
            self.assertEqual(len(lines), 260)
            self.assertEqual(lines[0], "line-40")
            self.assertEqual(lines[-1], "line-299")
            ui_runtime.bootstrap_log_lines(tmp)

    def test_desktop_bootstrap_log_lines_uses_patched_runtime_base_dir(self):
        self._clear_live_log()
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "bot.log").write_text("desktop-one\ndesktop-two\n", encoding="utf-8")
            with mock.patch.object(desktop_ui, "runtime_base_dir", return_value=tmp) as base_dir:
                desktop_ui._bootstrap_log_lines()
            base_dir.assert_called_once_with()
            self.assertEqual(list(ui_runtime.live_log_lines), ["desktop-one", "desktop-two"])
            self.assertEqual(list(desktop_ui._LIVE_LOG_LINES), ["desktop-one", "desktop-two"])


class LiveLogHandlerTests(unittest.TestCase):
    def test_live_log_handler_is_installed_once_and_shared_with_desktop(self):
        root = logging.getLogger()
        original_handlers = list(root.handlers)
        saved_lines = list(ui_runtime.live_log_lines)
        saved_flag = ui_runtime._LOG_HANDLER_INSTALLED
        try:
            root.handlers = [h for h in root.handlers if not isinstance(h, ui_runtime._UiLogHandler)]
            ui_runtime._LOG_HANDLER_INSTALLED = False
            ui_runtime.live_log_lines.clear()
            ui_runtime.install_live_log_handler()
            desktop_ui._install_live_log_handler()
            handlers = [h for h in root.handlers if isinstance(h, ui_runtime._UiLogHandler)]
            self.assertEqual(len(handlers), 1)
            logger = logging.getLogger("dgsm.ui_runtime.test")
            logger.setLevel(logging.INFO)
            logger.propagate = True
            logger.info("marker-shared-log-line")
            self.assertTrue(any("marker-shared-log-line" in line for line in ui_runtime.live_log_lines))
            self.assertTrue(any("marker-shared-log-line" in line for line in desktop_ui._LIVE_LOG_LINES))
            matched = next(line for line in ui_runtime.live_log_lines if "marker-shared-log-line" in line)
            self.assertIn("INFO", matched)
        finally:
            root.handlers = original_handlers
            ui_runtime._LOG_HANDLER_INSTALLED = saved_flag
            ui_runtime.live_log_lines.clear()
            ui_runtime.live_log_lines.extend(saved_lines)


class RefreshAndCliTests(unittest.TestCase):
    def test_refresh_callback_roundtrip_and_desktop_alias_invocation(self):
        old = ui_runtime.get_refresh_callback()
        calls = []

        async def callback():
            calls.append("refresh")

        try:
            ui_runtime.set_refresh_callback(callback)
            self.assertIs(ui_runtime.get_refresh_callback(), callback)
            asyncio.run(ui_runtime.refresh_discord_panel())
            asyncio.run(desktop_ui._safe_refresh_discord_panel(timeout=1.0))
            self.assertEqual(calls, ["refresh", "refresh"])
            ui_runtime.set_refresh_callback(None)
            asyncio.run(ui_runtime.refresh_discord_panel())
            self.assertEqual(calls, ["refresh", "refresh"])
        finally:
            ui_runtime.set_refresh_callback(old)

    def test_safe_refresh_handles_errors_and_timeout_without_raising(self):
        old = ui_runtime.get_refresh_callback()
        try:
            async def failing():
                raise RuntimeError("refresh failed")

            ui_runtime.set_refresh_callback(failing)
            with self.assertLogs(level=logging.ERROR):
                asyncio.run(ui_runtime.safe_refresh_discord_panel(timeout=1.0))

            async def slow():
                await asyncio.sleep(0.05)

            ui_runtime.set_refresh_callback(slow)
            with self.assertLogs(level=logging.WARNING) as logs:
                asyncio.run(ui_runtime.safe_refresh_discord_panel(timeout=0.001))
            self.assertIn("timeout", "\n".join(logs.output).lower())
        finally:
            ui_runtime.set_refresh_callback(old)

    def test_run_cli_user_command_forwards_source_and_refreshes(self):
        old = ui_runtime.get_refresh_callback()
        calls = []

        async def callback():
            calls.append("refresh")

        refresh_result = SimpleNamespace(ok=True, message="done", refresh=True)
        plain_result = SimpleNamespace(ok=False, message="bad command", refresh=False)
        try:
            ui_runtime.set_refresh_callback(callback)
            with mock.patch.object(
                ui_runtime, "execute_cli_command", new=mock.AsyncMock(return_value=refresh_result)
            ) as execute:
                ok, message = asyncio.run(ui_runtime.run_cli_user_command("list", source="test-source"))
            self.assertEqual((ok, message), (True, "done"))
            execute.assert_awaited_once_with("list", source="test-source")
            self.assertEqual(calls, ["refresh"])
            with mock.patch.object(
                ui_runtime, "execute_cli_command", new=mock.AsyncMock(return_value=plain_result)
            ) as execute_desktop:
                result = asyncio.run(desktop_ui._run_cli_user_command("help"))
            self.assertEqual(result, (False, "bad command"))
            execute_desktop.assert_awaited_once_with("help", source="desktop-ui")
            self.assertEqual(calls, ["refresh"])
        finally:
            ui_runtime.set_refresh_callback(old)


class StartWebUiTokenTests(unittest.TestCase):
    class _FakeServer:
        instances = []

        def __init__(self, address, handler_cls):
            self.address = address
            self.handler_cls = handler_cls
            self.served = False
            StartWebUiTokenTests._FakeServer.instances.append(self)

        def serve_forever(self):
            self.served = True

    class _FakeThread:
        def __init__(self, *args, **kwargs):
            self.args = args
            self.kwargs = kwargs
            self.started = False

        def start(self):
            self.started = True

        def is_alive(self):
            return self.started

        def join(self, timeout=None):
            return None

    def setUp(self):
        self.saved_state = (web_ui._SERVER, web_ui._THREAD, web_ui._WEB_UI_TOKEN, web_ui._LOOP)
        self.saved_callback = ui_runtime.get_refresh_callback()
        self.saved_flag = ui_runtime._LOG_HANDLER_INSTALLED
        web_ui._SERVER = None
        web_ui._THREAD = None
        web_ui._WEB_UI_TOKEN = None
        StartWebUiTokenTests._FakeServer.instances = []

    def tearDown(self):
        web_ui._SERVER, web_ui._THREAD, web_ui._WEB_UI_TOKEN, web_ui._LOOP = self.saved_state
        ui_runtime.set_refresh_callback(self.saved_callback)
        ui_runtime._LOG_HANDLER_INSTALLED = self.saved_flag

    def test_start_resolves_token_once_logs_no_token_and_keeps_started_behavior(self):
        async def callback():
            return None

        loop = mock.Mock()
        with mock.patch.dict(
            os.environ,
            {"DGSM_WEB_UI_ENABLED": "true", "DGSM_WEB_UI_HOST": "127.0.0.1", "DGSM_WEB_UI_PORT": "8765"},
        ), mock.patch.object(web_ui, "ThreadingHTTPServer", StartWebUiTokenTests._FakeServer), \
                mock.patch.object(web_ui.threading, "Thread", StartWebUiTokenTests._FakeThread), \
                mock.patch.object(ui_runtime, "bootstrap_log_lines"), \
                mock.patch.object(ui_runtime, "install_live_log_handler"), \
                mock.patch.object(web_ui, "_resolve_web_ui_token", return_value="resolved-secret-token") as resolve:
            with self.assertLogs(level=logging.INFO) as logs:
                self.assertTrue(web_ui.start_web_ui(loop, refresh_callback=callback))
                self.assertTrue(web_ui.start_web_ui(loop, refresh_callback=callback))
            output = "\n".join(logs.output)
        resolve.assert_called_once_with()
        self.assertEqual(web_ui._WEB_UI_TOKEN, "resolved-secret-token")
        self.assertIs(ui_runtime.get_refresh_callback(), callback)
        self.assertEqual(len(StartWebUiTokenTests._FakeServer.instances), 1)
        self.assertEqual(StartWebUiTokenTests._FakeServer.instances[0].address, ("127.0.0.1", 8765))
        self.assertTrue(web_ui.is_web_ui_started())
        self.assertNotIn("resolved-secret-token", output)
        self.assertIn("[WEB-UI] started", output)

    def test_disabled_web_ui_does_not_resolve_token(self):
        with mock.patch.dict(os.environ, {"DGSM_WEB_UI_ENABLED": "false"}), \
                mock.patch.object(web_ui, "_resolve_web_ui_token") as resolve:
            self.assertFalse(web_ui.start_web_ui(mock.Mock()))
        resolve.assert_not_called()
        self.assertIsNone(web_ui._SERVER)
        self.assertIsNone(web_ui._WEB_UI_TOKEN)

    def test_bind_failure_does_not_resolve_or_persist_token(self):
        with mock.patch.dict(os.environ, {"DGSM_WEB_UI_ENABLED": "true"}), \
                mock.patch.object(web_ui, "ThreadingHTTPServer", side_effect=OSError("bind failed")), \
                mock.patch.object(ui_runtime, "bootstrap_log_lines"), \
                mock.patch.object(ui_runtime, "install_live_log_handler"), \
                mock.patch.object(web_ui, "_resolve_web_ui_token") as resolve:
            with self.assertLogs(level=logging.ERROR):
                self.assertFalse(web_ui.start_web_ui(mock.Mock()))
        resolve.assert_not_called()
        self.assertIsNone(web_ui._WEB_UI_TOKEN)
        self.assertIsNone(web_ui._SERVER)
        self.assertFalse(web_ui.is_web_ui_started())


if __name__ == "__main__":
    unittest.main()
