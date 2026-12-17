import sys
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import AsyncMock, patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import cli_commands
import desktop_ui
import rest_bridge


def _config() -> dict:
    return {
        "parameters": ["-AdminPassword=secret"],
        "rest_api": {
            "enabled": True,
            "base_url": "http://127.0.0.1:8212",
            "auth": {
                "type": "basic",
                "username": "admin",
                "password_from_parameter": "AdminPassword",
            },
            "actions": {
                "enabled": True,
                "commands": {
                    "announce": {
                        "method": "POST",
                        "path": "/v1/api/announce",
                        "arguments": [
                            {
                                "name": "message",
                                "required": True,
                                "consume_rest": True,
                                "max_length": 500,
                            }
                        ],
                    },
                    "save": {"method": "POST", "path": "/v1/api/save", "arguments": []},
                },
            },
        },
    }


class RestBridgeTests(unittest.IsolatedAsyncioTestCase):
    def test_actions_require_both_feature_flags(self):
        config = _config()
        config["rest_api"]["actions"]["enabled"] = False
        self.assertEqual([], rest_bridge.describe_rest_actions(config))
        config["rest_api"]["actions"]["enabled"] = True
        config["rest_api"]["enabled"] = False
        self.assertEqual([], rest_bridge.describe_rest_actions(config))

    def test_lifecycle_actions_and_paths_are_never_exposed(self):
        config = _config()
        config["rest_api"]["actions"]["commands"].update(
            {
                "shutdown": {"method": "POST", "path": "/v1/api/shutdown"},
                "hidden-stop": {"method": "POST", "path": "/v1/api/stop"},
                "nested-stop": {"method": "POST", "path": "/v1/api/stop/now"},
                "encoded-stop": {"method": "POST", "path": "/v1/api/%73top/now"},
                "external": {"method": "POST", "path": "https://example.com/action"},
            }
        )
        self.assertEqual(
            ["announce <message>", "save"],
            rest_bridge.describe_rest_actions(config),
        )

    async def test_executes_configured_action_with_bounded_body_and_auth(self):
        captured = {}

        def fake_http(url, headers, timeout, body):
            captured.update(url=url, headers=headers, timeout=timeout, body=body)
            return {"message": "announced"}

        with patch("rest_bridge._http_action", side_effect=fake_http):
            ok, message = await rest_bridge.execute_rest_action(
                "Palworld",
                _config(),
                "announce",
                ["Hello", "guild"],
                running=True,
            )

        self.assertTrue(ok)
        self.assertIn("announced", message)
        self.assertEqual("http://127.0.0.1:8212/v1/api/announce", captured["url"])
        self.assertEqual({"message": "Hello guild"}, captured["body"])
        self.assertTrue(captured["headers"]["Authorization"].startswith("Basic "))

    def test_snapshot_cache_signature_changes_with_credentials(self):
        first = _config()
        second = _config()
        second["parameters"] = ["-AdminPassword=changed"]
        first_signature = rest_bridge._cache_config_signature(first["rest_api"], first)
        self.assertEqual(
            first_signature,
            rest_bridge._cache_config_signature(first["rest_api"], first),
        )
        self.assertNotEqual(
            first_signature,
            rest_bridge._cache_config_signature(second["rest_api"], second),
        )

    async def test_shared_cli_dispatches_api_actions(self):
        config = _config()
        with (
            patch("cli_commands._resolve_server", return_value=("Palworld", None)),
            patch("cli_commands._is_running", return_value=True),
            patch.dict(cli_commands.SERVER_CONFIGS, {"Palworld": config}, clear=True),
            patch("cli_commands.execute_rest_action", new=AsyncMock(return_value=(True, "Palworld: announced"))) as action,
            patch("cli_commands.write_action_log"),
        ):
            result = await cli_commands.execute_cli_command(
                'api Palworld announce "Hello guild"',
                source="test",
            )

        self.assertTrue(result.ok)
        self.assertTrue(result.refresh)
        action.assert_awaited_once_with(
            "Palworld",
            config,
            "announce",
            ["Hello guild"],
            running=True,
        )

    async def test_malformed_cli_quotes_are_rejected(self):
        with patch("cli_commands.write_action_log"):
            result = await cli_commands.execute_cli_command('api Palworld announce "unfinished', source="test")
        self.assertFalse(result.ok)
        self.assertIn("No command provided", result.message)

    def test_player_metric_uses_only_enabled_available_api_data(self):
        rows = [
            {
                "rest": {
                    "enabled": True,
                    "available": True,
                    "sections": {"metrics": {"currentplayernum": 3, "maxplayernum": 32}},
                }
            },
            {
                "rest": {
                    "enabled": False,
                    "available": True,
                    "sections": {"metrics": {"currentplayernum": 99, "maxplayernum": 99}},
                }
            },
            {
                "rest": {
                    "enabled": True,
                    "available": False,
                    "sections": {"metrics": {"currentplayernum": 99, "maxplayernum": 99}},
                }
            },
        ]
        self.assertEqual("3/32 | 1 API", desktop_ui._api_player_metric(rows))

    def test_resource_process_scan_is_cached_for_two_seconds(self):
        clock = {"now": desktop_ui._APP_STARTED_TS + 100.0}
        with (
            patch.object(desktop_ui, "_METRICS_CACHE", {}),
            patch.object(desktop_ui, "_METRICS_CACHE_TS", 0.0),
            patch.object(desktop_ui.time, "time", side_effect=lambda: clock["now"]),
            patch("desktop_ui._collect_server_process_metrics", return_value={}) as server_scan,
            patch(
                "desktop_ui._collect_bot_process_metrics",
                return_value={"cpu": 0.0, "rss": 0, "read_bps": 0.0, "write_bps": 0.0},
            ),
        ):
            desktop_ui._collect_system_metrics([])
            clock["now"] += 1.0
            desktop_ui._collect_system_metrics([])
            self.assertEqual(1, server_scan.call_count, "scan inside the 2s window should hit cache")
            clock["now"] += 3.0
            desktop_ui._collect_system_metrics([])
        self.assertEqual(2, server_scan.call_count, "scan after the 2s window should refresh")

    def test_generic_player_aliases_are_counted_once_per_server(self):
        for current in ("players", "player_count", "current_players", "online_players"):
            for maximum in ("max_players", "player_limit", "slots"):
                rows = [{"rest": {"enabled": True, "available": True, "sections": {
                    "status": {current.upper(): 3, maximum: 20},
                    "duplicate": {current: 3, maximum: 20},
                }}}]
                self.assertEqual("3/20 | 1 API", desktop_ui._api_player_metric(rows))

    def test_palworld_and_player_list_precede_generic_aliases(self):
        rows = [{"rest": {"enabled": True, "available": True, "sections": {
            "metrics": {"currentplayernum": 0, "maxplayernum": 32, "current_players": 99},
            "players": {"players": [1, 2]},
        }}}]
        self.assertEqual("0/32 | 1 API", desktop_ui._api_player_metric(rows))
        del rows[0]["rest"]["sections"]["metrics"]["currentplayernum"]
        self.assertEqual("2/32 | 1 API", desktop_ui._api_player_metric(rows))

    async def test_collect_snapshot_returns_positive_sections_summary_and_cache_refresh(self):
        config = _config()
        config["rest_api"].update({
            "endpoints": {"metrics": "/v1/api/metrics", "info": "/v1/api/info"},
            "poll": ["metrics", "info"],
            "cache_seconds": 60,
        })
        clock = {"now": 1000.0}
        requests = []

        def fake_get(url, headers, timeout):
            requests.append((url, dict(headers), timeout))
            if url.endswith("/v1/api/metrics"):
                return {"currentplayernum": 3, "maxplayernum": 32, "serverfps": 60, "uptime": 120}
            return {"version": "1.2.3"}

        rest_bridge._CACHE.clear()
        self.addCleanup(rest_bridge._CACHE.clear)
        with patch.object(rest_bridge, "_http_get_json", side_effect=fake_get), \
             patch.object(rest_bridge.time, "time", side_effect=lambda: clock["now"]):
            first = await rest_bridge.collect_rest_snapshot("alpha", config, True)
            clock["now"] = 1001.0
            cached = await rest_bridge.collect_rest_snapshot("alpha", config, True)
            requests_after_cache_hit = len(requests)
            clock["now"] = 1061.0
            refreshed = await rest_bridge.collect_rest_snapshot("alpha", config, True)

        self.assertTrue(first["available"])
        self.assertEqual("ok", first["status"])
        self.assertEqual({
            "metrics": {"currentplayernum": 3, "maxplayernum": 32, "serverfps": 60, "uptime": 120},
            "info": {"version": "1.2.3"},
        }, first["sections"])
        self.assertEqual({}, first["errors"])
        self.assertEqual(
            ["players: 3/32", "fps: 60", "uptime: 120s", "version: 1.2.3"],
            first["summary"],
        )
        self.assertEqual(1000, first["updated_at"])
        self.assertEqual(first, cached)
        self.assertEqual(2, requests_after_cache_hit, "cache hit must not fetch endpoints again")
        self.assertEqual(
            [
                "http://127.0.0.1:8212/v1/api/metrics",
                "http://127.0.0.1:8212/v1/api/info",
            ],
            [request[0] for request in requests[:2]],
        )
        self.assertEqual("Basic YWRtaW46c2VjcmV0", requests[0][1]["Authorization"])
        self.assertEqual(2, requests[0][2])
        self.assertEqual(1061, refreshed["updated_at"])
        self.assertEqual(4, len(requests), "expired cache must fetch endpoints again")

    async def test_collect_snapshot_marks_partial_and_polls_when_stopped(self):
        config = _config()
        config["rest_api"].update({
            "endpoints": {"metrics": "/v1/api/metrics", "info": "/v1/api/info"},
            "poll": ["metrics", "info"],
            "poll_when_stopped": True,
        })

        def fake_get(url, headers, timeout):
            if url.endswith("/v1/api/metrics"):
                return {"currentplayernum": 1, "maxplayernum": 8}
            raise urllib.error.URLError("connection refused")

        rest_bridge._CACHE.clear()
        self.addCleanup(rest_bridge._CACHE.clear)
        with patch.object(rest_bridge, "_http_get_json", side_effect=fake_get):
            snapshot = await rest_bridge.collect_rest_snapshot("alpha", config, False)

        self.assertTrue(snapshot["available"])
        self.assertEqual("partial", snapshot["status"])
        self.assertEqual({"metrics": {"currentplayernum": 1, "maxplayernum": 8}}, snapshot["sections"])
        self.assertEqual({"info": "connection refused"}, snapshot["errors"])
        self.assertEqual(["players: 1/8"], snapshot["summary"])


if __name__ == "__main__":
    unittest.main()
