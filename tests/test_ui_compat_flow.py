"""Characterize the Discord panel refresh, button and command routing flow offline.

These tests run the real ui/commands/cli_commands functions against fake Discord
objects. No gateway, REST call, process start or real sleep is involved.
"""
import ast
import asyncio
import sys
import types
import unittest
from pathlib import Path
from unittest import mock
from unittest.mock import AsyncMock, Mock, patch

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

import discord
import cli_commands
import commands as command_module
import context
import runtime_status
import server_manager
import steam_integration
import ui


def source_functions(filename, names, namespace):
    """Compile selected top-level functions without executing module imports/decorators."""
    source = SRC / filename
    tree = ast.parse(source.read_text(encoding="utf-8-sig"))
    nodes = [
        node for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names
    ]
    for node in nodes:
        node.decorator_list = []
    module = ast.Module(
        body=[
            ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0),
            *nodes,
        ],
        type_ignores=[],
    )
    exec(compile(ast.fix_missing_locations(module), str(source), "exec"), namespace)
    return namespace


def _user(role_name):
    return types.SimpleNamespace(roles=[types.SimpleNamespace(name=role_name)])


def _bad_response(status=400, reason="Bad Request"):
    return types.SimpleNamespace(status=status, reason=reason)


def _http_error(code, message="error"):
    return discord.HTTPException(_bad_response(), {"code": code, "message": message})


def _not_found():
    return discord.NotFound(_bad_response(404, "Not Found"), "Unknown Interaction")


class FakeProcess:
    def __init__(self, running=True, raises=False):
        self.running = running
        self.raises = raises

    def is_running(self):
        if self.raises:
            raise RuntimeError("process scan failed")
        return self.running


class FakeChannel:
    def __init__(self, channel_id=99001):
        self.id = channel_id
        self.sent = []
        self.send_error = None

    async def send(self, content=None, **kwargs):
        if self.send_error is not None:
            raise self.send_error
        self.sent.append((content, kwargs))
        return "channel-message"


class FakeMessage:
    def __init__(self, components=None):
        self.components = [] if components is None else components
        self.edits = []

    async def edit(self, **kwargs):
        self.edits.append(kwargs)
        return self


class FakeResponse:
    def __init__(self, done=False):
        self.done = done
        self.deferred = []
        self.messages = []
        self.defer_error = None
        self.send_error = None

    def is_done(self):
        return self.done

    async def defer(self, **kwargs):
        if self.defer_error is not None:
            raise self.defer_error
        self.deferred.append(kwargs)
        self.done = True
        return True

    async def send_message(self, content, **kwargs):
        if self.send_error is not None:
            raise self.send_error
        self.messages.append((content, kwargs))
        return ("send_message", content)


class FakeFollowup:
    def __init__(self):
        self.sent = []
        self.error = None

    async def send(self, content=None, **kwargs):
        if self.error is not None:
            raise self.error
        self.sent.append((content, kwargs))
        return "followup-message"


class FakeInteraction:
    def __init__(self, user=None, channel=None, message=None, done=False):
        self.user = user
        self.channel = channel if channel is not None else FakeChannel()
        self.message = message
        self.response = FakeResponse(done)
        self.followup = FakeFollowup()
        self.edited_original = []
        self.edit_error = None

    async def edit_original_response(self, content=None):
        if self.edit_error is not None:
            raise self.edit_error
        self.edited_original.append(content)
        return "edited-original"


class ImmediateSleepAsyncio:
    """Expose the real asyncio module but turn the button busy-wait sleeps into yields."""

    async def sleep(self, _delay):
        await asyncio.sleep(0)

    def __getattr__(self, name):
        return getattr(asyncio, name)


class PanelRefreshFlowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        locks_patch = patch.object(ui, "_PANEL_LOCKS", {})
        locks_patch.start()
        self.addCleanup(locks_patch.stop)
        status_patch = patch.dict(runtime_status._STATUS, {}, clear=True)
        status_patch.start()
        self.addCleanup(status_patch.stop)

    async def test_parallel_refresh_for_same_channel_id_serializes_until_first_finishes(self):
        events = []
        purge_started = asyncio.Event()
        release_purge = asyncio.Event()
        purge_calls = 0

        async def clean_channel(channel):
            nonlocal purge_calls
            purge_calls += 1
            current = purge_calls
            events.append(f"purge-start-{current}")
            if current == 1:
                purge_started.set()
                await release_purge.wait()
            events.append(f"purge-end-{current}")
            return True

        async def update_status_message(channel, ip_address, user=None):
            events.append(f"post-{purge_calls}")

        notify = Mock()
        first_channel = types.SimpleNamespace(id=501)
        second_channel = types.SimpleNamespace(id=501)
        with patch.object(ui, "clean_channel", clean_channel), \
                patch.object(ui, "update_status_message", update_status_message), \
                patch.object(ui, "_notify_desktop_ui_refresh", notify), \
                patch.object(context, "safe_get_ip", return_value="203.0.113.5"):
            first = asyncio.create_task(ui.refresh_status_panel(first_channel))
            await asyncio.wait_for(purge_started.wait(), timeout=1.0)
            self.assertIn(501, ui._PANEL_LOCKS)
            self.assertTrue(ui._PANEL_LOCKS[501].locked())
            second = asyncio.create_task(ui.refresh_status_panel(second_channel))
            for _ in range(10):
                await asyncio.sleep(0)
            self.assertEqual(["purge-start-1"], events)
            self.assertFalse(second.done())
            release_purge.set()
            await asyncio.wait_for(asyncio.gather(first, second), timeout=1.0)

        self.assertEqual(
            ["purge-start-1", "purge-end-1", "post-1", "purge-start-2", "purge-end-2", "post-2"],
            events,
        )
        self.assertEqual(2, notify.call_count)
        self.assertEqual({501}, set(ui._PANEL_LOCKS))
        self.assertFalse(ui._PANEL_LOCKS[501].locked())

    async def test_refresh_different_channels_do_not_block_each_other(self):
        events = []
        first_started = asyncio.Event()
        release_first = asyncio.Event()

        async def clean_channel(channel):
            if channel.id == 601:
                events.append("A-purge-start")
                first_started.set()
                await release_first.wait()
                events.append("A-purge-end")
            else:
                events.append("B-purge-start")
                events.append("B-purge-end")
            return True

        async def update_status_message(channel, ip_address, user=None):
            events.append("A-post" if channel.id == 601 else "B-post")

        channel_a = types.SimpleNamespace(id=601)
        channel_b = types.SimpleNamespace(id=602)
        with patch.object(ui, "clean_channel", clean_channel), \
                patch.object(ui, "update_status_message", update_status_message), \
                patch.object(ui, "_notify_desktop_ui_refresh", Mock()), \
                patch.object(context, "safe_get_ip", return_value="203.0.113.6"):
            task_a = asyncio.create_task(ui.refresh_status_panel(channel_a))
            await asyncio.wait_for(first_started.wait(), timeout=1.0)
            task_b = asyncio.create_task(ui.refresh_status_panel(channel_b))
            await asyncio.wait_for(task_b, timeout=1.0)
            self.assertEqual(
                ["A-purge-start", "B-purge-start", "B-purge-end", "B-post"],
                events,
            )
            self.assertFalse(task_a.done())
            self.assertEqual({601, 602}, set(ui._PANEL_LOCKS))
            self.assertIsNot(ui._PANEL_LOCKS[601], ui._PANEL_LOCKS[602])
            self.assertTrue(ui._PANEL_LOCKS[601].locked())
            self.assertFalse(ui._PANEL_LOCKS[602].locked())
            release_first.set()
            await asyncio.wait_for(task_a, timeout=1.0)
        self.assertEqual(
            ["A-purge-start", "B-purge-start", "B-purge-end", "B-post", "A-purge-end", "A-post"],
            events,
        )

    async def test_refresh_purges_channel_with_limit_100_before_posting_panel(self):
        events = []

        async def purge(limit):
            events.append(("purge", limit))
            return []

        async def post(channel, ip_address, user=None):
            events.append(("post", channel, ip_address, user))

        channel = types.SimpleNamespace(id=701, purge=purge)
        user = _user("Admin")
        with patch.object(context, "safe_get_ip", return_value="203.0.113.7"), \
                patch.object(ui, "update_status_message", post), \
                patch.object(ui, "_notify_desktop_ui_refresh", Mock()) as notify:
            await ui.refresh_status_panel(channel, user=user)

        self.assertEqual(
            [("purge", 100), ("post", channel, "203.0.113.7", user)],
            events,
        )
        notify.assert_called_once_with()

    async def test_failed_purge_skips_post_but_still_notifies_desktop(self):
        async def purge(limit):
            raise RuntimeError("Missing Access")

        channel = types.SimpleNamespace(id=702, purge=purge)
        with patch.object(ui, "update_status_message", AsyncMock()) as post, \
                patch.object(ui, "_notify_desktop_ui_refresh", Mock()) as notify, \
                patch.object(context, "safe_get_ip") as get_ip:
            with self.assertLogs(level="ERROR") as logs:
                await ui.refresh_status_panel(channel)

        post.assert_not_awaited()
        get_ip.assert_not_called()
        notify.assert_called_once_with()
        self.assertTrue(any("Kanalbereinigung fehlgeschlagen" in line for line in logs.output))
        self.assertFalse(ui._PANEL_LOCKS[702].locked())

    async def test_post_exception_propagates_releases_lock_and_skips_notification(self):
        async def purge(limit):
            return []

        calls = []

        async def post(channel, ip_address, user=None):
            calls.append(channel)
            if len(calls) == 1:
                raise RuntimeError("discord edit failed")

        channel = types.SimpleNamespace(id=703, purge=purge)
        with patch.object(ui, "update_status_message", post), \
                patch.object(ui, "_notify_desktop_ui_refresh", Mock()) as notify, \
                patch.object(context, "safe_get_ip", return_value="203.0.113.8"):
            with self.assertRaisesRegex(RuntimeError, "discord edit failed"):
                await ui.refresh_status_panel(channel)
            self.assertEqual(1, len(calls))
            notify.assert_not_called()
            self.assertFalse(ui._PANEL_LOCKS[703].locked())

            await ui.refresh_status_panel(channel)

        self.assertEqual(2, len(calls))
        notify.assert_called_once_with()
        self.assertFalse(ui._PANEL_LOCKS[703].locked())

    async def test_cancelled_refresh_drains_post_releases_lock_without_notification(self):
        post_started = asyncio.Event()
        release_post = asyncio.Event()
        posted = []

        async def clean_channel(channel):
            return True

        async def update_status_message(channel, ip_address, user=None):
            post_started.set()
            await release_post.wait()
            posted.append("panel")

        channel = types.SimpleNamespace(id=704)
        notify = Mock()
        with patch.object(ui, "clean_channel", clean_channel), \
                patch.object(ui, "update_status_message", update_status_message), \
                patch.object(ui, "_notify_desktop_ui_refresh", notify), \
                patch.object(context, "safe_get_ip", return_value="203.0.113.9"):
            task = asyncio.create_task(ui.refresh_status_panel(channel))
            await asyncio.wait_for(post_started.wait(), timeout=1.0)
            task.cancel()
            await asyncio.sleep(0)
            self.assertFalse(task.done())
            release_post.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertEqual(["panel"], posted)
            notify.assert_not_called()
            self.assertFalse(ui._PANEL_LOCKS[704].locked())

            await ui.refresh_status_panel(channel)

        self.assertEqual(["panel", "panel"], posted)
        notify.assert_called_once_with()


class ChannelMaintenanceTests(unittest.IsolatedAsyncioTestCase):
    async def test_clean_channel_purges_with_limit_100_and_returns_true(self):
        calls = []

        async def purge(limit):
            calls.append(limit)
            return []

        self.assertTrue(await ui.clean_channel(types.SimpleNamespace(purge=purge)))
        self.assertEqual([100], calls)

    async def test_clean_channel_returns_false_and_logs_purge_failure(self):
        async def purge(limit):
            raise RuntimeError("Missing Access")

        with self.assertLogs(level="ERROR") as logs:
            result = await ui.clean_channel(types.SimpleNamespace(purge=purge))

        self.assertFalse(result)
        self.assertTrue(any(
            "Kanalbereinigung fehlgeschlagen" in line and "Missing Access" in line
            for line in logs.output
        ))

    async def test_disable_all_buttons_copies_only_buttons_as_disabled_gray_view(self):
        first = types.SimpleNamespace(type=2, label="Start", row=0)
        select = types.SimpleNamespace(type=3, label=None, row=1)
        second = types.SimpleNamespace(type=2, label="Update", row=2)
        message = FakeMessage([
            types.SimpleNamespace(children=[first, select]),
            types.SimpleNamespace(children=[second]),
        ])

        await ui.disable_all_buttons(message)

        self.assertEqual(1, len(message.edits))
        view = message.edits[0]["view"]
        self.assertIsInstance(view, discord.ui.View)
        buttons = list(view.children)
        self.assertEqual(["Start", "Update"], [button.label for button in buttons])
        self.assertEqual([True, True], [button.disabled for button in buttons])
        self.assertEqual([discord.ButtonStyle.gray, discord.ButtonStyle.gray], [button.style for button in buttons])
        self.assertEqual([0, 2], [button.row for button in buttons])

    async def test_disable_all_buttons_logs_edit_and_shape_failures(self):
        async def failing_edit(**kwargs):
            raise RuntimeError("Unknown Message")

        message = FakeMessage([types.SimpleNamespace(children=[types.SimpleNamespace(type=2, label="Start", row=0)])])
        message.edit = failing_edit
        with self.assertLogs(level="ERROR") as logs:
            await ui.disable_all_buttons(message)
        self.assertTrue(any("Button-Deaktivierung fehlgeschlagen" in line for line in logs.output))

        malformed = types.SimpleNamespace(edit=AsyncMock())
        with self.assertLogs(level="ERROR") as logs:
            await ui.disable_all_buttons(malformed)
        malformed.edit.assert_not_awaited()
        self.assertTrue(any("Button-Deaktivierung fehlgeschlagen" in line for line in logs.output))


class StatusMessageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        status_patch = patch.dict(runtime_status._STATUS, {}, clear=True)
        status_patch.start()
        self.addCleanup(status_patch.stop)

    async def test_get_server_status_labels_busy_operations(self):
        cases = [
            ("update", "🟡 Update läuft"),
            ("backup", "🟡 Backup läuft"),
            ("start", "🟡 Start läuft"),
            ("stop", "🟡 Stopp läuft"),
            ("restore", "🟡 Restore läuft"),
            ("", "🟡 Aktiv"),
            ("custom", "🟡 Aktiv"),
        ]
        for index, (label, expected) in enumerate(cases):
            name = f"Busy{index}"
            runtime_status.begin_operation(name, label)
            self.assertEqual(expected, await ui.get_server_status(name))
            runtime_status.end_operation_success(name)

    async def test_get_server_status_reports_failed_details_truncated_to_72_chars(self):
        runtime_status.begin_operation("FailDetails", "start")
        runtime_status.end_operation_failed("FailDetails", "  Crash\n  beim   Start  ")
        self.assertEqual("🔴 Fehler: Crash beim Start", await ui.get_server_status("FailDetails"))

        runtime_status.begin_operation("FailEmpty")
        runtime_status.end_operation_failed("FailEmpty", "")
        self.assertEqual("🔴 Fehler", await ui.get_server_status("FailEmpty"))

        runtime_status.begin_operation("FailLong")
        runtime_status.end_operation_failed("FailLong", "A" * 80)
        self.assertEqual("🔴 Fehler: " + "A" * 72 + "...", await ui.get_server_status("FailLong"))

    async def test_get_server_status_uses_process_state_when_no_operation_state(self):
        with patch.object(ui, "server_processes", {
            "Run": FakeProcess(True),
            "Broken": FakeProcess(True, raises=True),
        }):
            self.assertEqual("🟢 Läuft", await ui.get_server_status("Run"))
            self.assertEqual("🚫 Gestoppt", await ui.get_server_status("Broken"))
            self.assertEqual("🚫 Gestoppt", await ui.get_server_status("Missing"))

    async def test_update_status_message_reloads_paths_and_posts_embed_with_control_view(self):
        events = []
        sent = []
        servers = {"Alpha": "/srv/alpha", "Beta": "/srv/beta", "Gamma": "/srv/gamma", "Delta": "/srv/delta"}
        app_ids = {"Alpha": "100", "Beta": "200", "Gamma": "300"}

        async def send(content=None, **kwargs):
            events.append("send")
            sent.append((content, kwargs))

        channel = types.SimpleNamespace(id=8100, send=send)
        runtime_status.begin_operation("Beta", "update")
        runtime_status.begin_operation("Gamma", "start")
        runtime_status.end_operation_failed("Gamma", "Crash beim Start")
        user = _user("Player")

        with patch.object(ui, "load_server_paths", Mock(side_effect=lambda: events.append("load_paths"))), \
                patch.object(ui, "load_server_configs", Mock(side_effect=lambda: events.append("load_configs"))), \
                patch.object(ui, "SERVER_PATHS", dict(servers)), \
                patch.object(ui, "server_processes", {"Alpha": FakeProcess(True)}), \
                patch.object(ui, "get_config_value", Mock(side_effect=lambda name, key: app_ids.get(name) if key == "app_id" else None)) as get_config_value, \
                patch.object(context, "DOMAIN", "guild.invalid"):
            await ui.update_status_message(channel, "198.51.100.9", user=user)

        self.assertEqual(["load_paths", "load_configs", "send"], events)
        self.assertEqual(1, len(sent))
        content, kwargs = sent[0]
        self.assertIsNone(content)
        embed = kwargs["embed"]
        view = kwargs["view"]
        self.assertEqual("⚙️ Server Management", embed.title)
        self.assertEqual(0x3498db, embed.colour.value)
        self.assertEqual(
            [("🌐 IP", "198.51.100.9\n (guild.invalid)"), ("ℹ️ Hinweis", "Buttons nur für Admin/Player")],
            [(field.name, field.value) for field in embed.fields[:2]],
        )
        self.assertTrue(all(field.inline is False for field in embed.fields))
        self.assertEqual(
            "• **Alpha**: 🟢 Läuft\n"
            "• **Beta**: 🟡 Update läuft\n"
            "• **Gamma**: 🔴 Fehler: Crash beim Start\n"
            "• **Delta**: 🚫 Gestoppt",
            embed.fields[2].value,
        )
        self.assertIsInstance(view, ui.ServerControlView)
        self.assertTrue(view.access)
        self.assertEqual(
            [(name, "app_id") for name in servers],
            [call.args for call in get_config_value.call_args_list],
        )
        children = list(view.children)
        self.assertEqual(8, len(children))
        self.assertIsInstance(children[0], ui.RefreshButton)
        self.assertEqual(("🔄 Aktualisieren", discord.ButtonStyle.blurple, False, 0), (
            children[0].label, children[0].style, children[0].disabled, children[0].row,
        ))
        server_buttons = children[1:5]
        self.assertEqual(["Alpha", "Beta", "Gamma", "Delta"], [button.name for button in server_buttons])
        self.assertEqual(
            [
                (discord.ButtonStyle.red, False, 1),
                (discord.ButtonStyle.gray, True, 1),
                (discord.ButtonStyle.green, False, 1),
                (discord.ButtonStyle.green, False, 1),
            ],
            [(button.style, button.disabled, button.row) for button in server_buttons],
        )
        update_buttons = children[5:]
        self.assertEqual(["Alpha", "Beta", "Gamma"], [button.name for button in update_buttons])
        self.assertEqual(
            [("Alpha - Update", True, 2), ("Beta - Update", True, 2), ("Gamma - Update", False, 2)],
            [(button.label, button.disabled, button.row) for button in update_buttons],
        )

    async def test_update_status_message_disables_controls_without_eligible_role(self):
        for user in (None, _user("Guest")):
            with self.subTest(user=user):
                sent = []

                async def send(content=None, **kwargs):
                    sent.append((content, kwargs))

                channel = types.SimpleNamespace(id=8101, send=send)
                with patch.object(ui, "load_server_paths", Mock()), \
                        patch.object(ui, "load_server_configs", Mock()), \
                        patch.object(ui, "SERVER_PATHS", {"Alpha": "/srv/alpha"}), \
                        patch.object(ui, "server_processes", {}), \
                        patch.object(ui, "get_config_value", Mock(return_value="100")), \
                        patch.object(context, "DOMAIN", ""):
                    await ui.update_status_message(channel, "198.51.100.10", user=user)

                view = sent[0][1]["view"]
                self.assertFalse(view.access)
                children = list(view.children)
                self.assertEqual(3, len(children))
                refresh, server_button, update_button = children
                self.assertIsInstance(refresh, ui.RefreshButton)
                self.assertFalse(refresh.disabled)
                self.assertIsInstance(server_button, ui.ServerButton)
                self.assertTrue(server_button.disabled)
                self.assertIsInstance(update_button, ui.UpdateButton)
                self.assertTrue(update_button.disabled)


class InteractionHelperTests(unittest.IsolatedAsyncioTestCase):
    async def test_safe_inter_defer_reports_acknowledged_expired_and_failed_interactions(self):
        inter = FakeInteraction()
        self.assertTrue(await ui.safe_inter_defer(inter))
        self.assertEqual([{"ephemeral": True}], inter.response.deferred)

        inter = FakeInteraction(done=True)
        self.assertTrue(await ui.safe_inter_defer(inter, ephemeral=False))
        self.assertEqual([], inter.response.deferred)

        inter = FakeInteraction()
        inter.response.defer_error = _not_found()
        self.assertFalse(await ui.safe_inter_defer(inter))

        inter = FakeInteraction()
        inter.response.defer_error = _http_error(40060, "Interaction has already been acknowledged.")
        self.assertTrue(await ui.safe_inter_defer(inter))

        inter = FakeInteraction()
        inter.response.defer_error = _http_error(10062, "Unknown interaction")
        with self.assertLogs(level="WARNING") as logs:
            self.assertFalse(await ui.safe_inter_defer(inter))
        self.assertTrue(any("safe_inter_defer HTTPException" in line for line in logs.output))

        inter = FakeInteraction()
        inter.response.defer_error = RuntimeError("boom")
        with self.assertLogs(level="WARNING") as logs:
            self.assertFalse(await ui.safe_inter_defer(inter))
        self.assertTrue(any("safe_inter_defer: boom" in line for line in logs.output))

    async def test_safe_inter_send_uses_response_or_edits_deferred_original(self):
        inter = FakeInteraction()
        self.assertEqual(("send_message", "hi"), await ui.safe_inter_send(inter, "hi"))
        self.assertEqual([("hi", {"ephemeral": True})], inter.response.messages)

        inter = FakeInteraction(done=True)
        self.assertEqual("edited-original", await ui.safe_inter_send(inter, "hello"))
        self.assertEqual(["hello"], inter.edited_original)
        self.assertEqual([], inter.response.messages)

        inter = FakeInteraction(done=True)
        inter.edit_error = _not_found()
        self.assertEqual("followup-message", await ui.safe_inter_send(inter, "hello"))
        self.assertEqual([("hello", {"ephemeral": True})], inter.followup.sent)

        inter = FakeInteraction()
        inter.response.send_error = _http_error(40060, "already acknowledged")
        self.assertEqual("followup-message", await ui.safe_inter_send(inter, "later"))
        self.assertEqual([("later", {"ephemeral": True})], inter.followup.sent)

    async def test_safe_inter_send_falls_back_to_channel_for_expired_or_failed_interactions(self):
        notice = "Antwort konnte nicht privat zugestellt werden. Bitte Aktion erneut ausführen."

        inter = FakeInteraction()
        inter.response.send_error = _not_found()
        self.assertEqual("channel-message", await ui.safe_inter_send(inter, "private", ephemeral=True))
        self.assertEqual([(notice, {})], inter.channel.sent)

        inter = FakeInteraction()
        inter.response.send_error = _not_found()
        self.assertEqual("channel-message", await ui.safe_inter_send(inter, "public text", ephemeral=False))
        self.assertEqual([("public text", {})], inter.channel.sent)

        inter = FakeInteraction()
        inter.response.send_error = _http_error(10062, "Unknown interaction")
        self.assertEqual("channel-message", await ui.safe_inter_send(inter, "private"))
        self.assertEqual([(notice, {})], inter.channel.sent)

        inter = FakeInteraction()
        inter.response.send_error = RuntimeError("network down")
        with self.assertLogs(level="WARNING") as logs:
            self.assertEqual("channel-message", await ui.safe_inter_send(inter, "private"))
        self.assertTrue(any("safe_inter_send failed" in line for line in logs.output))
        self.assertEqual([(notice, {})], inter.channel.sent)

        inter = FakeInteraction()
        inter.response.send_error = _http_error(40060, "already acknowledged")
        inter.followup.error = RuntimeError("followup lost")
        self.assertEqual("channel-message", await ui.safe_inter_send(inter, "private"))
        self.assertEqual([(notice, {})], inter.channel.sent)

        inter = FakeInteraction()
        inter.response.send_error = _not_found()
        inter.channel.send_error = RuntimeError("channel closed")
        with self.assertLogs(level="WARNING") as logs:
            self.assertIsNone(await ui.safe_inter_send(inter, "private"))
        self.assertTrue(any("safe_inter_send channel fallback failed" in line for line in logs.output))

    def test_notify_desktop_ui_refresh_delegates_and_swallows_failures(self):
        notify = Mock()
        fake_desktop = types.ModuleType("desktop_ui")
        fake_desktop.notify_external_refresh = notify
        with patch.dict(sys.modules, {"desktop_ui": fake_desktop}):
            ui._notify_desktop_ui_refresh("panel updated")
        notify.assert_called_once_with("panel updated")

        notify.side_effect = RuntimeError("desktop gone")
        with patch.dict(sys.modules, {"desktop_ui": fake_desktop}):
            ui._notify_desktop_ui_refresh("ignored failure")
        self.assertEqual(2, notify.call_count)

        with patch.dict(sys.modules, {"desktop_ui": None}):
            ui._notify_desktop_ui_refresh("import failure swallowed")


class ButtonCallbackTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        locks_patch = patch.object(ui, "_PANEL_LOCKS", {})
        locks_patch.start()
        self.addCleanup(locks_patch.stop)
        status_patch = patch.dict(runtime_status._STATUS, {}, clear=True)
        status_patch.start()
        self.addCleanup(status_patch.stop)
        asyncio_patch = patch.object(ui, "asyncio", ImmediateSleepAsyncio())
        asyncio_patch.start()
        self.addCleanup(asyncio_patch.stop)

    def test_discord_and_cli_surfaces_share_service_owners(self):
        self.assertIs(ui.start_server, server_manager.start_server)
        self.assertIs(ui.stop_server, server_manager.stop_server)
        self.assertIs(ui.server_processes, server_manager.server_processes)
        self.assertIs(cli_commands.start_server, server_manager.start_server)
        self.assertIs(cli_commands.stop_server, server_manager.stop_server)
        self.assertIs(cli_commands.restart_server, server_manager.restart_server)
        self.assertIs(cli_commands.server_processes, server_manager.server_processes)
        self.assertIs(cli_commands.run_update, steam_integration.run_update)

    async def test_refresh_button_defers_and_refreshes_channel_for_user(self):
        user = _user("Guest")
        inter = FakeInteraction(user=user)
        button = ui.RefreshButton()
        self.assertEqual(("🔄 Aktualisieren", discord.ButtonStyle.blurple, 0), (button.label, button.style, button.row))
        with patch.object(ui, "refresh_status_panel", AsyncMock()) as refresh:
            await asyncio.wait_for(button.callback(inter), timeout=1.0)
        refresh.assert_awaited_once_with(inter.channel, user=user)
        self.assertEqual([{"ephemeral": True}], inter.response.deferred)

    async def test_server_button_start_success_refreshes_panel_and_reports(self):
        user = _user("Admin")
        inter = FakeInteraction(user=user, message=FakeMessage())
        start = AsyncMock(return_value=True)
        stop = AsyncMock(return_value=True)
        refresh = AsyncMock()
        disable = AsyncMock()
        send = AsyncMock()
        log = Mock()
        with patch.object(ui, "server_processes", {}), \
                patch.object(ui, "start_server", start), \
                patch.object(ui, "stop_server", stop), \
                patch.object(ui, "refresh_status_panel", refresh), \
                patch.object(ui, "disable_all_buttons", disable), \
                patch.object(ui, "safe_inter_send", send), \
                patch.object(ui, "write_action_log", log):
            button = ui.ServerButton("S", discord.ButtonStyle.green, row=1)
            await asyncio.wait_for(button.callback(inter), timeout=1.0)

        start.assert_awaited_once_with("S")
        stop.assert_not_awaited()
        disable.assert_awaited_once_with(inter.message)
        self.assertEqual(2, refresh.await_count)
        self.assertEqual(
            [mock.call(inter.channel, user=user), mock.call(inter.channel, user=user)],
            refresh.await_args_list,
        )
        log.assert_called_once_with("start", "S", "success")
        send.assert_awaited_once_with(inter, "✅ S gestartet!", ephemeral=True)
        self.assertEqual([{"ephemeral": True}], inter.response.deferred)
        self.assertEqual(("S", "S", discord.ButtonStyle.green, 1), (button.name, button.label, button.style, button.row))

    async def test_server_button_stop_failure_refreshes_around_running_action(self):
        user = _user("Admin")
        inter = FakeInteraction(user=user, message=FakeMessage())
        order = []
        stop_started = asyncio.Event()
        release_stop = asyncio.Event()

        async def fake_stop(name):
            order.append(("stop", name))
            runtime_status.begin_operation(name, "stop")
            stop_started.set()
            await release_stop.wait()
            runtime_status.end_operation_success(name)
            return False

        start = AsyncMock(return_value=True)
        refresh = AsyncMock(side_effect=lambda channel, user=None: order.append(("refresh", channel, user)))
        disable = AsyncMock(side_effect=lambda message: order.append("disable"))
        send = AsyncMock(side_effect=lambda inter_, content, **kwargs: order.append(("send", content, kwargs)))
        log = Mock(side_effect=lambda *args: order.append(("log",) + args))
        with patch.object(ui, "server_processes", {"S": FakeProcess(True)}), \
                patch.object(ui, "stop_server", fake_stop), \
                patch.object(ui, "start_server", start), \
                patch.object(ui, "refresh_status_panel", refresh), \
                patch.object(ui, "disable_all_buttons", disable), \
                patch.object(ui, "safe_inter_send", send), \
                patch.object(ui, "write_action_log", log):
            button = ui.ServerButton("S", discord.ButtonStyle.red, row=1)
            task = asyncio.create_task(button.callback(inter))
            await asyncio.wait_for(stop_started.wait(), timeout=1.0)
            for _ in range(20):
                if refresh.await_count >= 1:
                    break
                await asyncio.sleep(0)
            self.assertEqual(1, refresh.await_count)
            self.assertFalse(task.done())
            self.assertEqual(["disable", ("stop", "S"), ("refresh", inter.channel, user)], order)
            release_stop.set()
            await asyncio.wait_for(task, timeout=1.0)

        self.assertEqual(
            [
                "disable",
                ("stop", "S"),
                ("refresh", inter.channel, user),
                ("log", "stop", "S", "failed"),
                ("send", "❌ Fehler beim Stop!", {"ephemeral": True}),
                ("refresh", inter.channel, user),
            ],
            order,
        )
        start.assert_not_awaited()
        send.assert_awaited_once_with(inter, "❌ Fehler beim Stop!", ephemeral=True)
        self.assertEqual([{"ephemeral": True}], inter.response.deferred)

    async def test_server_button_denies_unpermitted_user_before_any_control_action(self):
        user = _user("Guest")
        inter = FakeInteraction(user=user, message=FakeMessage())
        start = AsyncMock(return_value=True)
        stop = AsyncMock(return_value=True)
        refresh = AsyncMock()
        disable = AsyncMock()
        send = AsyncMock()
        log = Mock()
        with patch.object(ui, "start_server", start), \
                patch.object(ui, "stop_server", stop), \
                patch.object(ui, "refresh_status_panel", refresh), \
                patch.object(ui, "disable_all_buttons", disable), \
                patch.object(ui, "safe_inter_send", send), \
                patch.object(ui, "write_action_log", log):
            await ui.ServerButton("S", discord.ButtonStyle.green, row=1).callback(inter)

        log.assert_called_once_with("access_denied", "S", "failed", f"User:{user}")
        send.assert_awaited_once_with(inter, "❌ Keine Berechtigung!", ephemeral=True)
        start.assert_not_awaited()
        stop.assert_not_awaited()
        refresh.assert_not_awaited()
        disable.assert_not_awaited()
        self.assertEqual([], inter.response.deferred)

    async def test_server_button_continues_when_disable_buttons_fails(self):
        user = _user("Admin")
        inter = FakeInteraction(user=user, message=FakeMessage())
        start = AsyncMock(return_value=True)
        send = AsyncMock()
        with patch.object(ui, "server_processes", {}), \
                patch.object(ui, "start_server", start), \
                patch.object(ui, "refresh_status_panel", AsyncMock()), \
                patch.object(ui, "disable_all_buttons", AsyncMock(side_effect=RuntimeError("message gone"))), \
                patch.object(ui, "safe_inter_send", send), \
                patch.object(ui, "write_action_log", Mock()):
            await asyncio.wait_for(
                ui.ServerButton("S", discord.ButtonStyle.green, row=1).callback(inter),
                timeout=1.0,
            )
        start.assert_awaited_once_with("S")
        send.assert_awaited_once_with(inter, "✅ S gestartet!", ephemeral=True)

    async def test_update_button_denies_unpermitted_user(self):
        user = _user("Guest")
        inter = FakeInteraction(user=user, message=FakeMessage())
        refresh = AsyncMock()
        send = AsyncMock()
        log = Mock()
        update_owner = AsyncMock(return_value=(True, "Installed"))
        with patch.object(ui, "refresh_status_panel", refresh), \
                patch.object(ui, "safe_inter_send", send), \
                patch.object(ui, "write_action_log", log), \
                patch.object(steam_integration, "run_update", update_owner):
            button = ui.UpdateButton("S", row=1)
            self.assertEqual(("S - Update", discord.ButtonStyle.gray), (button.label, button.style))
            await button.callback(inter)

        log.assert_called_once_with("access_denied", "S", "failed", f"User:{user}")
        send.assert_awaited_once_with(inter, "❌ Keine Berechtigung!", ephemeral=True)
        update_owner.assert_not_awaited()
        refresh.assert_not_awaited()
        self.assertEqual([], inter.response.deferred)

    async def test_update_button_rejects_running_server_without_starting_update(self):
        user = _user("Admin")
        inter = FakeInteraction(user=user, message=FakeMessage())
        refresh = AsyncMock()
        send = AsyncMock()
        disable = AsyncMock()
        update_owner = AsyncMock(return_value=(True, "Installed"))
        with patch.object(ui, "server_processes", {"S": FakeProcess(True)}), \
                patch.object(ui, "refresh_status_panel", refresh), \
                patch.object(ui, "disable_all_buttons", disable), \
                patch.object(ui, "safe_inter_send", send), \
                patch.object(ui, "write_action_log", Mock()) as log, \
                patch.object(steam_integration, "run_update", update_owner):
            await ui.UpdateButton("S", row=1).callback(inter)

        refresh.assert_awaited_once_with(inter.channel, user=user)
        send.assert_awaited_once_with(inter, "❌ Update nicht möglich: Server läuft!", ephemeral=True)
        update_owner.assert_not_awaited()
        disable.assert_not_awaited()
        log.assert_not_called()
        self.assertEqual([{"ephemeral": True}], inter.response.deferred)

    async def test_update_button_reports_existing_busy_operation_without_starting_update(self):
        user = _user("Admin")
        inter = FakeInteraction(user=user, message=FakeMessage())
        runtime_status.begin_operation("S", "update")
        refresh = AsyncMock()
        send = AsyncMock()
        disable = AsyncMock()
        update_owner = AsyncMock(return_value=(True, "Installed"))
        with patch.object(ui, "server_processes", {}), \
                patch.object(ui, "refresh_status_panel", refresh), \
                patch.object(ui, "disable_all_buttons", disable), \
                patch.object(ui, "safe_inter_send", send), \
                patch.object(ui, "write_action_log", Mock()) as log, \
                patch.object(steam_integration, "run_update", update_owner):
            await ui.UpdateButton("S", row=1).callback(inter)

        refresh.assert_awaited_once_with(inter.channel, user=user)
        send.assert_awaited_once_with(inter, "ℹ️ Für S läuft bereits eine Aktion.", ephemeral=True)
        update_owner.assert_not_awaited()
        disable.assert_not_awaited()
        log.assert_not_called()

    async def test_update_button_formats_success_failure_busy_and_truncated_messages(self):
        user = _user("Admin")
        cases = [
            ((True, "Installed build 42"), "✅ Update erfolgreich für S: Installed build 42", "success", "Installed build 42"),
            ((False, "boom"), "❌ Update fehlgeschlagen für S: boom", "failed", "boom"),
            ((False, ""), "❌ Update fehlgeschlagen für S: Unbekannter Fehler", "failed", ""),
            ((False, "Für S läuft bereits eine Aktion."), "ℹ️ S: Für S läuft bereits eine Aktion.", "failed", "Für S läuft bereits eine Aktion."),
            ((True, "x" * 400), "✅ Update erfolgreich für S: " + "x" * 320 + "...", "success", "x" * 320 + "..."),
        ]
        for result_pair, response, status, detail in cases:
            with self.subTest(result=result_pair):
                inter = FakeInteraction(user=user, message=FakeMessage())
                update_owner = AsyncMock(return_value=result_pair)
                refresh = AsyncMock()
                disable = AsyncMock()
                send = AsyncMock()
                log = Mock()
                with patch.object(ui, "server_processes", {}), \
                        patch.object(ui, "refresh_status_panel", refresh), \
                        patch.object(ui, "disable_all_buttons", disable), \
                        patch.object(ui, "safe_inter_send", send), \
                        patch.object(ui, "write_action_log", log), \
                        patch.object(steam_integration, "run_update", update_owner):
                    await asyncio.wait_for(ui.UpdateButton("S", row=1).callback(inter), timeout=1.0)

                update_owner.assert_awaited_once_with("S")
                disable.assert_awaited_once_with(inter.message)
                self.assertEqual(2, refresh.await_count)
                self.assertEqual(
                    [mock.call(inter.channel, user=user), mock.call(inter.channel, user=user)],
                    refresh.await_args_list,
                )
                log.assert_called_once_with("update", "S", status, detail)
                send.assert_awaited_once_with(inter, response, ephemeral=True)
                self.assertEqual([{"ephemeral": True}], inter.response.deferred)


class CommandRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_refresh_main_panel_refreshes_channel_and_notifies_desktop(self):
        channel = types.SimpleNamespace(id=4242)
        get_channel = Mock(return_value=channel)
        refresh = AsyncMock()
        notify = Mock()
        user = _user("Admin")
        with patch.object(command_module, "bot", types.SimpleNamespace(get_channel=get_channel)), \
                patch.object(command_module, "CHANNEL", 4242), \
                patch.object(command_module, "refresh_status_panel", refresh), \
                patch.object(command_module, "_notify_desktop_ui_refresh", notify):
            await command_module.refresh_main_panel(user=user)

        get_channel.assert_called_once_with(4242)
        refresh.assert_awaited_once_with(channel, user=user)
        notify.assert_called_once_with()

    async def test_refresh_main_panel_without_channel_still_notifies_desktop(self):
        get_channel = Mock(return_value=None)
        refresh = AsyncMock()
        notify = Mock()
        with patch.object(command_module, "bot", types.SimpleNamespace(get_channel=get_channel)), \
                patch.object(command_module, "CHANNEL", 4242), \
                patch.object(command_module, "refresh_status_panel", refresh), \
                patch.object(command_module, "_notify_desktop_ui_refresh", notify):
            await command_module.refresh_main_panel()

        get_channel.assert_called_once_with(4242)
        refresh.assert_not_awaited()
        notify.assert_called_once_with()

    async def test_cli_dispatches_lifecycle_commands_to_shared_service_owners(self):
        cases = [
            ("start S", "start_server", True, True, "S: started", "success"),
            ("stop S", "stop_server", False, False, "S: stop failed", "failed"),
            ("restart S", "restart_server", True, True, "S: restarted", "success"),
            ("update S", "run_update", (True, "Installed"), True, "S: Installed", "success"),
            ("update S", "run_update", (False, ""), False, "S: update failed", "failed"),
            ("update S", "run_update", (True, "y" * 300), True, "S: " + "y" * 260 + "...", "success"),
        ]
        for command_line, owner_name, owner_return, expected_ok, expected_message, expected_status in cases:
            with self.subTest(command=command_line, owner=owner_name, result=owner_return):
                owners = {
                    name: AsyncMock()
                    for name in ("start_server", "stop_server", "restart_server", "run_update")
                }
                owners[owner_name].return_value = owner_return
                log = Mock()
                with patch.multiple(
                    cli_commands,
                    _resolve_server=Mock(return_value=("S", None)),
                    write_action_log=log,
                    **owners,
                ):
                    result = await cli_commands.execute_cli_command(command_line, source="test")

                self.assertTrue(result.refresh)
                self.assertEqual(expected_ok, result.ok)
                self.assertEqual(expected_message, result.message)
                owners[owner_name].assert_awaited_once_with("S")
                for other_name, other in owners.items():
                    if other_name != owner_name:
                        other.assert_not_awaited()
                log.assert_called_once()
                args = log.call_args.args
                self.assertEqual(("cli", "S", expected_status), args[:3])
                self.assertIn("source=test", args[3])

    async def test_cli_returns_resolution_error_without_calling_service_owners(self):
        owners = {
            name: AsyncMock()
            for name in ("start_server", "stop_server", "restart_server", "run_update")
        }
        log = Mock()
        with patch.multiple(
            cli_commands,
            _resolve_server=Mock(return_value=(None, "Server not found: X")),
            write_action_log=log,
            **owners,
        ):
            result = await cli_commands.execute_cli_command("start X", source="test")

        self.assertFalse(result.ok)
        self.assertFalse(result.refresh)
        self.assertEqual("Server not found: X", result.message)
        for owner in owners.values():
            owner.assert_not_awaited()
        log.assert_called_once()
        self.assertEqual(("cli", "X", "failed"), log.call_args.args[:3])

    async def test_cli_slash_command_routes_to_shared_executor_and_refreshes_on_request(self):
        calls = []

        async def safe_defer(ctx, ephemeral=True):
            calls.append(("defer", ephemeral))

        async def safe_send(ctx, message, *, embed=None, ephemeral=True):
            calls.append(("send", message, ephemeral))

        execute = AsyncMock(return_value=cli_commands.CliExecutionResult(True, "S: started", refresh=True))
        refresh = AsyncMock()
        scope = source_functions("commands.py", {"run_cli_command"}, {
            "safe_defer": safe_defer,
            "safe_send": safe_send,
            "execute_cli_command": execute,
            "refresh_main_panel": refresh,
            "_render_cli_reply": command_module._render_cli_reply,
        })
        ctx = types.SimpleNamespace(author=types.SimpleNamespace(id=4242), user=_user("Admin"))

        await scope["run_cli_command"](ctx, "  start S  ")
        self.assertEqual(
            [("defer", True), ("send", "✅ CLI `start S`\nS: started", True)],
            calls,
        )
        execute.assert_awaited_once_with("start S", source="discord:4242")
        refresh.assert_awaited_once_with(user=ctx.user)

        calls.clear()
        execute.reset_mock()
        refresh.reset_mock()
        execute.return_value = cli_commands.CliExecutionResult(False, "line1\nline2", refresh=False)
        await scope["run_cli_command"](ctx, "restart S")
        self.assertEqual(
            [("defer", True), ("send", "❌ CLI `restart S`\n```text\nline1\nline2\n```", True)],
            calls,
        )
        execute.assert_awaited_once_with("restart S", source="discord:4242")
        refresh.assert_not_awaited()

        calls.clear()
        execute.reset_mock()
        await scope["run_cli_command"](ctx, "   ")
        self.assertEqual(
            [("defer", True), ("send", "❌ Bitte ein CLI-Kommando angeben.", True)],
            calls,
        )
        execute.assert_not_awaited()
        refresh.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
