"""Release resilience regressions: first run, .env upgrade path, config fault
injection, bounded logging, log retention, PID recovery and REST defaults.

Run via tests/run_isolated.py only. Every write targets a TemporaryDirectory
inside the isolated workspace; synthetic secrets never leave the temp files,
and the caller's environment is restored after every test. Fakes stay duck-typed
so no real process, socket or server is started.
"""
import ast
import base64
import importlib
import json
import logging
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from cryptography.fernet import Fernet, InvalidToken

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

import app_paths
import config_store
import db
import pidcache
import psutil
import rest_bridge
import runtime_status
import security
import server_manager

# pydantic is optional in config_store; the fallback binds ValidationError to Exception.
PYDANTIC_SCHEMA = config_store.ValidationError is not Exception


class IsolatedEnvMixin:
    """Remove ambient DGSM/Discord/encryption values and restore them afterwards."""

    SENSITIVE_ENV = {"ENCRYPTION_KEY", "DOMAIN", "ADMIN_CHANNEL"}

    def _managed_env_keys(self):
        return [
            key for key in os.environ
            if key.startswith(("DGSM_", "DISCORD_")) or key in self.SENSITIVE_ENV
        ]

    def isolate_environment(self):
        saved = {key: os.environ[key] for key in self._managed_env_keys()}
        for key in saved:
            os.environ.pop(key, None)
        self.addCleanup(self._restore_environment, saved)

    def _restore_environment(self, saved):
        for key in self._managed_env_keys():
            os.environ.pop(key, None)
        os.environ.update(saved)


class FirstRunEnvironmentTests(IsolatedEnvMixin, unittest.TestCase):
    """Clean data directory without .env: real module bootstrap and first write."""

    def setUp(self):
        self.isolate_environment()
        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        base_patch = patch.object(app_paths, "runtime_base_dir", return_value=self._tempdir.name)
        base_patch.start()
        self.addCleanup(self._restore_security_module, base_patch)
        importlib.reload(security)

    @staticmethod
    def _restore_security_module(base_patch):
        try:
            base_patch.stop()
        finally:
            importlib.reload(security)

    @property
    def env_file(self):
        return os.path.join(self._tempdir.name, ".env")

    def _read_bytes(self):
        with open(self.env_file, "rb") as handle:
            return handle.read()

    def _key_line(self):
        lines = [
            line for line in self._read_bytes().decode("utf-8").splitlines()
            if line.startswith("ENCRYPTION_KEY=")
        ]
        self.assertEqual(1, len(lines), lines)
        return lines[0].split("=", 1)[1]

    def test_first_run_creates_key_and_encrypts_supplied_values(self):
        self.assertEqual(os.path.join(self._tempdir.name, ".env"), security.ENV_PATH)
        self.assertTrue(os.path.isfile(self.env_file))
        key = self._key_line()
        Fernet(key.encode())  # generated value is a usable Fernet key
        self.assertEqual([], [name for name in os.listdir(self._tempdir.name) if name != ".env"])

        os.environ["DISCORD_TOKEN"] = "synthetic-first-run-token"
        os.environ["DISCORD_CHANNEL"] = "100200300"
        result = security.ensure_env_values()

        self.assertEqual({
            "DISCORD_TOKEN": "synthetic-first-run-token",
            "DISCORD_CHANNEL": "100200300",
            "DISCORD_GUILD": "",
            "DISCORD_FREE_CHANNEL": "",
            "DOMAIN": "",
            "ADMIN_CHANNEL": "",
        }, result)
        raw = self._read_bytes()
        lines = [line for line in raw.decode("utf-8").splitlines() if line.strip()]
        self.assertEqual(3, len(lines), lines)
        self.assertEqual(f"ENCRYPTION_KEY={key}", lines[0])
        self.assertTrue(lines[1].startswith("DISCORD_TOKEN=gAAAA"), lines[1])
        self.assertTrue(lines[2].startswith("DISCORD_CHANNEL=gAAAA"), lines[2])
        stored_token = lines[1].split("=", 1)[1]
        stored_channel = lines[2].split("=", 1)[1]
        self.assertEqual(
            "synthetic-first-run-token",
            Fernet(key.encode()).decrypt(stored_token.encode()).decode(),
        )
        self.assertEqual(
            "100200300",
            Fernet(key.encode()).decrypt(stored_channel.encode()).decode(),
        )
        self.assertNotIn(b"synthetic-first-run-token", raw)
        self.assertNotIn(b"100200300", raw)

        mtime_before = os.stat(self.env_file).st_mtime_ns
        second = security.ensure_env_values()
        self.assertEqual(result, second)
        self.assertEqual(raw, self._read_bytes())
        self.assertEqual(mtime_before, os.stat(self.env_file).st_mtime_ns)

    def test_first_run_without_values_keeps_only_generated_key(self):
        self.assertEqual(f"ENCRYPTION_KEY={self._key_line()}", self._read_bytes().decode("utf-8").strip("\r\n"))
        before = self._read_bytes()
        mtime_before = os.stat(self.env_file).st_mtime_ns

        result = security.ensure_env_values()

        self.assertEqual({key: "" for key in security.SENSITIVE_KEYS}, result)
        self.assertEqual(before, self._read_bytes())
        self.assertEqual(mtime_before, os.stat(self.env_file).st_mtime_ns)

    def test_generated_key_is_reused_on_next_bootstrap(self):
        key = self._key_line()
        importlib.reload(security)  # second start against the same data directory

        self.assertEqual(os.path.join(self._tempdir.name, ".env"), security.ENV_PATH)
        self.assertEqual(key, self._key_line())
        token = security.encrypt_value("synthetic-roundtrip")
        self.assertEqual("synthetic-roundtrip", security.decrypt_value(token))
        self.assertEqual(b"synthetic-roundtrip", Fernet(key.encode()).decrypt(token.encode()))

    def test_missing_optional_keys_are_empty_and_not_persisted(self):
        os.environ["DISCORD_TOKEN"] = "synthetic-token-only"
        result = security.ensure_env_values()

        self.assertEqual("synthetic-token-only", result["DISCORD_TOKEN"])
        lines = [line for line in self._read_bytes().decode("utf-8").splitlines() if line.strip()]
        self.assertEqual(2, len(lines), lines)
        self.assertTrue(lines[0].startswith("ENCRYPTION_KEY="), lines[0])
        self.assertTrue(lines[1].startswith("DISCORD_TOKEN=gAAAA"), lines[1])
        for key in ("DISCORD_CHANNEL", "DISCORD_GUILD", "DISCORD_FREE_CHANNEL", "DOMAIN", "ADMIN_CHANNEL"):
            self.assertEqual("", result[key])
            self.assertNotIn(f"{key}=", "\n".join(lines))


class EnvUpgradePathTests(IsolatedEnvMixin, unittest.TestCase):
    """.env files written by older versions or manual edits migrate canonically."""

    def setUp(self):
        self.isolate_environment()
        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        self.env_path = os.path.join(self._tempdir.name, ".env")
        env_patch = patch.object(security, "ENV_PATH", self.env_path)
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def _write_bytes(self, raw):
        with open(self.env_path, "wb") as handle:
            handle.write(raw)

    def _read_bytes(self):
        with open(self.env_path, "rb") as handle:
            return handle.read()

    def _lines_for(self, key):
        return [
            line for line in self._read_bytes().decode("utf-8").splitlines()
            if (security._split_env_line(line) or ("", ""))[0] == key
        ]

    def test_legacy_mixed_env_is_canonicalized_and_stable(self):
        key = Fernet.generate_key().decode()
        token_winner = security.encrypt_value("synthetic-token-encrypted-winner")
        channel_winner = security.encrypt_value("synthetic-channel-encrypted-winner")
        free_channel = security.encrypt_value("synthetic-free-channel")
        guild_loser = security.encrypt_value("synthetic-guild-old-encrypted")
        guild_plain = "synthetic-guild-plain-winner"
        domain_plain = "synthetic-domain.invalid"
        admin_winner = "synthetic-admin-222"
        legacy_lines = [
            "# synthetic legacy .env for upgrade regression",
            "",
            f"export\tENCRYPTION_KEY={key}",
            "DISCORD_TOKEN=synthetic-token-plain-loser",
            f"export DISCORD_TOKEN={token_winner}",
            f"DISCORD_GUILD={guild_loser}",
            "DGSM_WEB_PORT=8080",
            f"DISCORD_GUILD={guild_plain}",
            "UNKNOWN=first",
            "UNKNOWN=second",
            "DISCORD_CHANNEL=synthetic-channel-plain-loser",
            f"  DISCORD_CHANNEL = {channel_winner}  ",
            f"export\tDISCORD_FREE_CHANNEL={free_channel}",
            f"DISCORD_FREE_CHANNEL={free_channel}",
            f"DOMAIN={domain_plain}",
            "export OTHER=keep",
            "exportFOO=bar",
            "ADMIN_CHANNEL=synthetic-admin-111",
            f"ADMIN_CHANNEL={admin_winner}",
            "LOOKALIKE_DISCORD_TOKEN=synthetic-lookalike-value",
        ]
        self._write_bytes(("\r\n".join(legacy_lines) + "\r\n").encode("utf-8"))
        read_key = None
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ENCRYPTION_KEY", None)
            read_key = security._read_key_from_envfile()
        self.assertEqual(key, read_key)

        result = security.ensure_env_values()

        self.assertEqual({
            "DISCORD_TOKEN": "synthetic-token-encrypted-winner",
            "DISCORD_CHANNEL": "synthetic-channel-encrypted-winner",
            "DISCORD_GUILD": guild_plain,
            "DISCORD_FREE_CHANNEL": "synthetic-free-channel",
            "DOMAIN": domain_plain,
            "ADMIN_CHANNEL": admin_winner,
        }, result)
        raw = self._read_bytes()
        lines = raw.decode("utf-8").splitlines()
        expected_head = [
            "# synthetic legacy .env for upgrade regression",
            "",
            f"export\tENCRYPTION_KEY={key}",
            "DGSM_WEB_PORT=8080",
            "UNKNOWN=first",
            "UNKNOWN=second",
            "export OTHER=keep",
            "exportFOO=bar",
            "LOOKALIKE_DISCORD_TOKEN=synthetic-lookalike-value",
            f"DISCORD_TOKEN={token_winner}",
            f"DISCORD_CHANNEL={channel_winner}",
        ]
        self.assertEqual(expected_head, lines[:11], lines)
        self.assertEqual(15, len(lines), lines)
        # The six managed keys are appended in SENSITIVE_KEYS order.
        self.assertEqual(
            ["DISCORD_TOKEN", "DISCORD_CHANNEL", "DISCORD_GUILD", "DISCORD_FREE_CHANNEL", "DOMAIN", "ADMIN_CHANNEL"],
            [line.split("=", 1)[0] for line in lines[-6:]],
        )
        appended = dict(line.split("=", 1) for line in lines[-6:])
        self.assertTrue(lines[11].startswith("DISCORD_GUILD=gAAAA"), lines[11])
        self.assertEqual(free_channel, appended["DISCORD_FREE_CHANNEL"])
        self.assertEqual(guild_plain, security.decrypt_value(appended["DISCORD_GUILD"]))
        self.assertEqual(domain_plain, security.decrypt_value(appended["DOMAIN"]))
        self.assertEqual(admin_winner, security.decrypt_value(appended["ADMIN_CHANNEL"]))
        for managed_key in ("DISCORD_GUILD", "DOMAIN", "ADMIN_CHANNEL"):
            self.assertTrue(appended[managed_key].startswith("gAAAA"), (managed_key, appended[managed_key]))
        self.assertEqual(1, len(self._lines_for("ENCRYPTION_KEY")))
        for plaintext in (
            "synthetic-token-plain-loser", "synthetic-token-encrypted-winner",
            "synthetic-channel-plain-loser", "synthetic-channel-encrypted-winner",
            "synthetic-guild-old-encrypted", guild_plain, "synthetic-free-channel",
            domain_plain, "synthetic-admin-111", admin_winner,
        ):
            self.assertNotIn(plaintext.encode(), raw)
        self.assertNotIn(b"export DISCORD_TOKEN", raw)
        self.assertNotIn(b"export\tDISCORD_FREE_CHANNEL", raw)

        mtime_before = os.stat(self.env_path).st_mtime_ns
        second = security.ensure_env_values()
        self.assertEqual(result, second)
        self.assertEqual(raw, self._read_bytes())
        self.assertEqual(mtime_before, os.stat(self.env_path).st_mtime_ns)

    def test_utf8_bom_before_first_key_is_migrated(self):
        """A UTF-8 BOM (Windows editors) must not block migration of the first key."""
        key = Fernet.generate_key().decode()
        self._write_bytes(
            b"\xef\xbb\xbfDISCORD_TOKEN=synthetic-bom-token\r\n"
            + f"ENCRYPTION_KEY={key}\r\n".encode("utf-8")
            + b"DISCORD_CHANNEL=123456789\r\n"
        )

        result = security.ensure_env_values()

        self.assertEqual("synthetic-bom-token", result["DISCORD_TOKEN"])
        self.assertEqual(1, len(self._lines_for("DISCORD_TOKEN")))
        raw = self._read_bytes()
        self.assertNotIn(b"synthetic-bom-token", raw)
        self.assertNotIn(b"\xef\xbb\xbf", raw)  # the canonical rewrite drops the BOM
        self.assertEqual(1, raw.count(b"ENCRYPTION_KEY="))
        self.assertEqual(key, security._read_key_from_envfile())

    def test_utf8_bom_before_existing_encryption_key_reuses_key(self):
        """A BOM ahead of ENCRYPTION_KEY must not hide it from the bootstrap lookup."""
        key = Fernet.generate_key().decode()
        self._write_bytes(b"\xef\xbb\xbfENCRYPTION_KEY=" + key.encode() + b"\r\n")

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ENCRYPTION_KEY", None)
            self.assertEqual(key, security._read_key_from_envfile())
            # No second key is appended: the persisted key is reused verbatim.
            self.assertEqual(key.encode(), security._get_or_create_key())

        after = self._read_bytes()
        self.assertEqual(b"\xef\xbb\xbfENCRYPTION_KEY=" + key.encode() + b"\r\n", after)
        self.assertEqual(1, after.count(b"ENCRYPTION_KEY="))

    def test_non_utf8_legacy_env_resolves_empty_and_is_left_untouched(self):
        """An undecodable .env is ignored with a warning and never rewritten."""
        samples = (
            "DISCORD_TOKEN=synthetic-utf16-token\r\n".encode("utf-16"),
            "DISCORD_TOKEN=synthetic-latin1-t\u00f6ken\r\n".encode("latin-1"),
        )
        for raw in samples:
            with self.subTest(prefix=raw[:2]):
                self._write_bytes(raw)

                with self.assertLogs(level="WARNING") as captured:
                    result = security.ensure_env_values()

                self.assertEqual({key: "" for key in security.SENSITIVE_KEYS}, result)
                self.assertEqual(raw, self._read_bytes())
                output = "\n".join(captured.output)
                self.assertIn("UnicodeDecodeError", output)
                self.assertNotIn("synthetic-utf16-token", output)
                self.assertNotIn("synthetic-latin1-t", output)

    def test_corrupt_ciphertext_resolves_empty_without_crash_or_repair(self):
        valid_channel = security.encrypt_value("synthetic-valid-channel")
        lines = [
            "# keep comment",
            "DISCORD_TOKEN=gAAAA-synthetic-corrupt-token",
            f"DISCORD_CHANNEL={valid_channel}",
            "DISCORD_GUILD=gAAAAABsynthetic-truncated-ciphertext",
        ]
        self._write_bytes(("\r\n".join(lines) + "\r\n").encode("utf-8"))
        before = self._read_bytes()

        with self.assertLogs(level="WARNING") as captured:
            result = security.ensure_env_values()

        self.assertEqual("", result["DISCORD_TOKEN"])
        self.assertEqual("", result["DISCORD_GUILD"])
        self.assertEqual("synthetic-valid-channel", result["DISCORD_CHANNEL"])
        self.assertEqual(before, self._read_bytes())  # corrupt lines are kept, not rewritten
        self.assertEqual(2, len(captured.records), captured.output)  # only the corrupt keys warn
        output = "\n".join(captured.output)
        self.assertNotIn("gAAAA-synthetic-corrupt-token", output)
        self.assertNotIn("gAAAAABsynthetic-truncated-ciphertext", output)
        self.assertNotIn("synthetic-valid-channel", output)
        with self.assertRaises(InvalidToken):
            security.decrypt_value("gAAAAABsynthetic-truncated-ciphertext")

        # An explicit environment value repairs the affected key on the next run.
        os.environ["DISCORD_TOKEN"] = "synthetic-repaired-token"
        with self.assertLogs(level="WARNING") as repaired_logs:
            repaired = security.ensure_env_values()

        self.assertEqual(1, len(repaired_logs.records), repaired_logs.output)  # only the untouched DISCORD_GUILD
        self.assertIn("DISCORD_GUILD", repaired_logs.output[0])
        self.assertNotIn("gAAAAABsynthetic-truncated-ciphertext", repaired_logs.output[0])

        self.assertEqual("synthetic-repaired-token", repaired["DISCORD_TOKEN"])
        stored_lines = self._read_bytes().decode("utf-8").splitlines()
        token_lines = [line for line in stored_lines if line.startswith("DISCORD_TOKEN=")]
        self.assertEqual(1, len(token_lines), stored_lines)
        stored_token = token_lines[0].split("=", 1)[1]
        self.assertTrue(stored_token.startswith("gAAAA"))
        self.assertEqual("synthetic-repaired-token", security.decrypt_value(stored_token))
        self.assertNotIn(b"synthetic-repaired-token", self._read_bytes())
        self.assertIn("DISCORD_GUILD=gAAAAABsynthetic-truncated-ciphertext", stored_lines)
        self.assertIn("# keep comment", stored_lines)


class ConfigStoreResilienceTests(unittest.TestCase):
    """server_config.json under missing, damaged and failing-storage conditions."""

    def setUp(self):
        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        self.base = self._tempdir.name
        self.config_path = os.path.join(self.base, "server_config.json")
        self.backup_path = f"{self.config_path}.bak"
        for name, value in (
            ("CONFIG_PATH", self.config_path),
            ("CONFIG_BACKUP_PATH", self.backup_path),
            ("CONFIG_CACHE", None),
            ("CONFIG_LAST_MODIFIED", 0),
        ):
            patcher = patch.object(config_store, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _write_config(self, content):
        with open(self.config_path, "w", encoding="utf-8") as handle:
            json.dump(content, handle)

    def _read_config(self):
        with open(self.config_path, "r", encoding="utf-8") as handle:
            return json.load(handle)

    def _reset_cache(self):
        config_store.CONFIG_CACHE = None
        config_store.CONFIG_LAST_MODIFIED = 0

    def _leftover_files(self):
        return sorted(os.listdir(self.base))

    def test_missing_config_returns_defaults_without_creating_file(self):
        loaded = config_store.load_config()

        self.assertEqual({"log_retention_days": 7, "server_paths": {}}, loaded)
        self.assertIs(loaded, config_store.CONFIG_CACHE)
        self.assertEqual(0, config_store.CONFIG_LAST_MODIFIED)
        self.assertFalse(os.path.exists(self.config_path))
        self.assertEqual([], self._leftover_files())

    def test_valid_config_roundtrip_preserves_entries_and_normalizes_defaults(self):
        config_store.save_config({
            "log_retention_days": 14,
            "server_paths": {
                "Synthetic A": {
                    "app_id": "2394010",
                    "executable": "Server.exe",
                    "install_dir": "/srv/synthetic-a",
                }
            },
        })
        self._reset_cache()

        loaded = config_store.load_config()

        self.assertEqual(14, loaded["log_retention_days"])
        entry = loaded["server_paths"]["Synthetic A"]
        self.assertEqual("2394010", entry["app_id"])
        self.assertEqual("Server.exe", entry["executable"])
        self.assertEqual("/srv/synthetic-a", entry["install_dir"])
        self.assertIsNone(entry["username"])
        self.assertIsNone(entry["instance_id"])
        self.assertIsNone(entry["password"])
        self.assertIs(loaded, config_store.load_config())  # served from the cache
        self.assertEqual(14, config_store.get_log_retention_days())
        self.assertEqual("2394010", config_store.get_config_value("Synthetic A", "app_id"))
        self.assertIsNone(config_store.get_config_value("Missing", "app_id"))

        self._write_config({"server_paths": {}})
        future = time.time() + 10
        os.utime(self.config_path, (future, future))
        self.assertEqual(7, config_store.load_config()["log_retention_days"])
        self.assertEqual(7, config_store.get_log_retention_days())

    def test_unknown_legacy_keys_do_not_break_load(self):
        self._write_config({
            "log_retention_days": 7,
            "health_check_interval": 5,
            "force_recover_on_start": True,
            "check_ports": True,
            "server_paths": {
                "Synthetic Port 8211": {
                    "app_id": "2394010",
                    "executable": "PalServer.exe",
                    "legacy_extra_field": "kept-or-dropped-without-error",
                }
            },
        })
        self._reset_cache()

        loaded = config_store.load_config()

        self.assertEqual(7, loaded["log_retention_days"])
        self.assertEqual("2394010", loaded["server_paths"]["Synthetic Port 8211"]["app_id"])
        self.assertEqual("PalServer.exe", loaded["server_paths"]["Synthetic Port 8211"]["executable"])
        raw_before = self._read_config()
        self.assertIn("health_check_interval", raw_before)  # loading never rewrites the file
        if PYDANTIC_SCHEMA:
            self.assertEqual({"log_retention_days", "server_paths"}, set(loaded))
            self.assertEqual(
                {"app_id", "executable", "username", "instance_id", "install_dir", "password"},
                set(loaded["server_paths"]["Synthetic Port 8211"]),
            )
            config_store.save_config(loaded)
            self.assertNotIn("health_check_interval", self._read_config())

    def test_corrupt_or_truncated_json_returns_defaults_and_recovers_after_fix(self):
        with open(self.config_path, "w", encoding="utf-8") as handle:
            handle.write('{"log_retention_days": 30, "server_paths": {"Synthetic": {"app_id": "1"}')
        with open(self.config_path, "r", encoding="utf-8") as handle:
            broken = handle.read()

        with self.assertLogs(level="CRITICAL") as captured:
            loaded = config_store.load_config()

        self.assertEqual({"log_retention_days": 7, "server_paths": {}}, loaded)
        self.assertTrue(any("Konfigurationsfehler" in line for line in captured.output), captured.output)
        self.assertEqual(0, config_store.CONFIG_LAST_MODIFIED)
        with open(self.config_path, "r", encoding="utf-8") as handle:
            self.assertEqual(broken, handle.read())

        self._write_config({"log_retention_days": 30, "server_paths": {}})
        loaded_after_fix = config_store.load_config()  # no cache reset: failures are not cached
        self.assertEqual(30, loaded_after_fix["log_retention_days"])

    @unittest.skipUnless(PYDANTIC_SCHEMA, "pydantic schema validation not installed")
    def test_schema_error_in_one_entry_resets_all_entries(self):
        """FINDING (pinned actual behavior): one invalid entry hides every valid server."""
        self._write_config({
            "log_retention_days": 12,
            "server_paths": {
                "Good": {"app_id": "2394010"},
                "Broken": {"executable": "server.exe"},  # app_id missing
            },
        })
        self._reset_cache()

        with self.assertLogs(level="CRITICAL") as captured:
            loaded = config_store.load_config()

        self.assertEqual({"log_retention_days": 7, "server_paths": {}}, loaded)
        self.assertTrue(any("Konfigurationsfehler (Schema)" in line for line in captured.output))
        self.assertIn("Good", self._read_config()["server_paths"])  # file itself is untouched

    def test_corrupt_config_does_not_recover_from_backup_file(self):
        """FINDING (pinned actual behavior): the .bak file is written but never read."""
        with open(self.config_path, "w", encoding="utf-8") as handle:
            handle.write('{"server_paths": {"Broken": ')
        with open(self.backup_path, "w", encoding="utf-8") as handle:
            json.dump({"log_retention_days": 21, "server_paths": {"Backup": {"app_id": "9"}}}, handle)
        with open(self.backup_path, "r", encoding="utf-8") as handle:
            backup_before = handle.read()
        self._reset_cache()

        with self.assertLogs(level="CRITICAL"):
            loaded = config_store.load_config()

        self.assertEqual({"log_retention_days": 7, "server_paths": {}}, loaded)
        self.assertEqual(backup_before, open(self.backup_path, "r", encoding="utf-8").read())

    def test_save_is_atomic_and_keeps_previous_version_as_backup(self):
        config_store.save_config({"log_retention_days": 5, "server_paths": {}})
        self.assertEqual(["server_config.json"], self._leftover_files())

        config_store.save_config({"log_retention_days": 6, "server_paths": {}})

        self.assertEqual(6, self._read_config()["log_retention_days"])
        with open(self.backup_path, "r", encoding="utf-8") as handle:
            self.assertEqual(5, json.load(handle)["log_retention_days"])
        self.assertEqual(["server_config.json", "server_config.json.bak"], self._leftover_files())
        self.assertEqual(6, config_store.CONFIG_CACHE["log_retention_days"])
        self.assertEqual(os.path.getmtime(self.config_path), config_store.CONFIG_LAST_MODIFIED)

    def test_failed_replace_preserves_previous_config_and_cache(self):
        config_store.save_config({"log_retention_days": 5, "server_paths": {}})
        before = self._read_config()

        with patch.object(config_store.os, "replace", side_effect=OSError("simulated replace failure")):
            with self.assertRaises(OSError):
                config_store.save_config({"log_retention_days": 6, "server_paths": {}})

        self.assertEqual(before, self._read_config())
        self.assertEqual(5, config_store.CONFIG_CACHE["log_retention_days"])
        self.assertEqual(["server_config.json", "server_config.json.bak"], self._leftover_files())

    def test_failed_temp_creation_propagates_without_touching_config(self):
        config_store.save_config({"log_retention_days": 5, "server_paths": {}})
        before = self._read_config()
        files_before = self._leftover_files()

        with patch.object(config_store.tempfile, "mkstemp", side_effect=PermissionError("simulated read-only data dir")):
            with self.assertRaises(PermissionError):
                config_store.save_config({"log_retention_days": 6, "server_paths": {}})

        self.assertEqual(before, self._read_config())
        self.assertEqual(5, config_store.CONFIG_CACHE["log_retention_days"])
        self.assertEqual(files_before, self._leftover_files())

    def test_backup_copy_failure_is_logged_and_save_continues(self):
        config_store.save_config({"log_retention_days": 5, "server_paths": {}})

        with patch.object(config_store.shutil, "copy2", side_effect=OSError("simulated backup failure")):
            with self.assertLogs(level="WARNING") as captured:
                config_store.save_config({"log_retention_days": 6, "server_paths": {}})

        self.assertEqual(6, self._read_config()["log_retention_days"])
        self.assertTrue(
            any("Config-Backup konnte nicht geschrieben werden" in line for line in captured.output),
            captured.output,
        )
        self.assertEqual(6, config_store.CONFIG_CACHE["log_retention_days"])

    @unittest.skipUnless(PYDANTIC_SCHEMA, "pydantic schema validation not installed")
    def test_invalid_schema_is_rejected_on_save_without_touching_file(self):
        config_store.save_config({"log_retention_days": 5, "server_paths": {}})
        before = self._read_config()

        with self.assertRaises(config_store.ValidationError):
            config_store.save_config({"log_retention_days": 0, "server_paths": {}})

        self.assertEqual(before, self._read_config())
        self.assertEqual(5, config_store.CONFIG_CACHE["log_retention_days"])
        self.assertEqual(["server_config.json"], self._leftover_files())

    def test_password_is_decrypted_only_for_password_key_and_corrupt_raises(self):
        encrypted = security.encrypt_value("synthetic-stored-password")
        config_store.save_config({
            "log_retention_days": 7,
            "server_paths": {
                "Synthetic": {"app_id": "1", "username": "synthetic-user", "password": encrypted}
            },
        })
        self._reset_cache()

        self.assertEqual("synthetic-stored-password", config_store.get_config_value("Synthetic", "password"))
        self.assertEqual("synthetic-user", config_store.get_config_value("Synthetic", "username"))
        self.assertEqual("1", config_store.get_config_value("Synthetic", "app_id"))

        # FINDING: an undecryptable stored password raises InvalidToken to the caller.
        config_store.save_config({
            "log_retention_days": 7,
            "server_paths": {"Synthetic": {"app_id": "1", "password": "gAAAA-synthetic-corrupt"}},
        })
        self._reset_cache()
        with self.assertRaises(InvalidToken):
            config_store.get_config_value("Synthetic", "password")


class LoggingConfigurationTests(unittest.TestCase):
    """context.py logging setup: bounded rotation and secret-free capture."""

    def setUp(self):
        root = logging.getLogger()
        self._saved_handlers = root.handlers[:]
        self._saved_level = root.level
        root.handlers[:] = []
        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        # Registered after the tempdir so the handler is closed before cleanup
        # (Windows keeps rotated log files locked otherwise).
        self.addCleanup(self._restore_root_logger)
        self.base = self._tempdir.name

    def _restore_root_logger(self):
        root = logging.getLogger()
        for handler in root.handlers[:]:
            if handler not in self._saved_handlers:
                try:
                    handler.close()
                except Exception:
                    pass
            root.handlers.remove(handler)
        root.handlers[:] = self._saved_handlers
        root.setLevel(self._saved_level)

    def test_context_logging_config_is_bounded_rotation(self):
        tree = ast.parse((SRC / "context.py").read_text(encoding="utf-8-sig"), filename="context.py")
        calls = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name) and node.func.value.id == "logging"
            and node.func.attr == "basicConfig"
        ]
        self.assertEqual(1, len(calls), "context.py must configure logging exactly once")
        call = calls[0]
        self.assertNotIn("filename", {keyword.arg for keyword in call.keywords})
        handler_calls = [node for node in ast.walk(call) if isinstance(node, ast.Call)]
        rotating_calls = [
            node for node in handler_calls
            if isinstance(node.func, ast.Name) and node.func.id == "RotatingFileHandler"
        ]
        plain_file_calls = [
            node for node in handler_calls
            if isinstance(node.func, ast.Name) and node.func.id in {"FileHandler", "WatchedFileHandler"}
        ]
        self.assertEqual(1, len(rotating_calls))
        self.assertEqual([], plain_file_calls)

        statement = ast.fix_missing_locations(ast.Module(body=[ast.Expr(value=call)], type_ignores=[]))
        namespace = {
            "logging": logging, "os": os, "sys": sys,
            "RotatingFileHandler": RotatingFileHandler, "_RUNTIME_BASE": self.base,
        }
        exec(compile(statement, "context.py", "exec"), namespace)

        root = logging.getLogger()
        rotating = [handler for handler in root.handlers if isinstance(handler, RotatingFileHandler)]
        self.assertEqual(1, len(rotating), root.handlers)
        self.assertTrue(any(
            type(handler) is logging.StreamHandler for handler in root.handlers
        ), root.handlers)
        handler = rotating[0]
        self.assertEqual(logging.INFO, root.level)
        self.assertEqual(10 * 1024 * 1024, handler.maxBytes)
        self.assertEqual(5, handler.backupCount)
        self.assertEqual("utf-8", handler.encoding)
        self.assertEqual(
            os.path.normcase(os.path.realpath(os.path.join(self.base, "bot.log"))),
            os.path.normcase(os.path.realpath(handler.baseFilename)),
        )
        self.assertGreater(handler.maxBytes, 0)
        self.assertLessEqual(handler.backupCount, 10)
        self.assertLessEqual(handler.maxBytes * (handler.backupCount + 1), 60 * 1024 * 1024)

        logging.getLogger("dgsm.release.logging.probe").info("synthetic logging probe line")
        for item in root.handlers:
            item.flush()
        with open(os.path.join(self.base, "bot.log"), "r", encoding="utf-8") as handle:
            content = handle.read()
        self.assertIn("synthetic logging probe line", content)

    def test_config_json_error_log_omits_config_content(self):
        config_path = os.path.join(self.base, "server_config.json")
        with open(config_path, "w", encoding="utf-8") as handle:
            handle.write('{"server_paths": {"x": "SYNTHETIC-SECRET-MARKER-7f3a"},')
        patches = [
            patch.object(config_store, "CONFIG_PATH", config_path),
            patch.object(config_store, "CONFIG_BACKUP_PATH", f"{config_path}.bak"),
            patch.object(config_store, "CONFIG_CACHE", None),
            patch.object(config_store, "CONFIG_LAST_MODIFIED", 0),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

        with self.assertLogs(level="CRITICAL") as captured:
            self.assertEqual({"log_retention_days": 7, "server_paths": {}}, config_store.load_config())

        output = "\n".join(captured.output)
        self.assertIn("Konfigurationsfehler", output)
        self.assertNotIn("SYNTHETIC-SECRET-MARKER-7f3a", output)

    @unittest.skipUnless(PYDANTIC_SCHEMA, "pydantic schema validation not installed")
    def test_schema_error_log_redacts_invalid_password_value(self):
        """A non-string stored password must not be echoed into the log."""
        config_path = os.path.join(self.base, "server_config.json")
        with open(config_path, "w", encoding="utf-8") as handle:
            json.dump({
                "log_retention_days": 7,
                "server_paths": {"Synthetic": {"app_id": "1", "password": 987654321}},
            }, handle)
        patches = [
            patch.object(config_store, "CONFIG_PATH", config_path),
            patch.object(config_store, "CONFIG_BACKUP_PATH", f"{config_path}.bak"),
            patch.object(config_store, "CONFIG_CACHE", None),
            patch.object(config_store, "CONFIG_LAST_MODIFIED", 0),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

        with self.assertLogs(level="CRITICAL") as captured:
            loaded = config_store.load_config()

        self.assertEqual({"log_retention_days": 7, "server_paths": {}}, loaded)
        output = "\n".join(captured.output)
        self.assertIn("Konfigurationsfehler (Schema)", output)
        self.assertIn("server_paths.Synthetic.password: Input should be a valid string", output)
        self.assertNotIn("987654321", output)
        self.assertNotIn("input_value", output)


class DatabaseRetentionTests(unittest.TestCase):
    """SQLite action log on a fresh temp database and the retention boundary."""

    def setUp(self):
        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        self.db_path = os.path.join(self._tempdir.name, "server_logs.db")
        db_patch = patch.object(db, "DB_PATH", self.db_path)
        db_patch.start()
        self.addCleanup(db_patch.stop)
        original = db._DB
        self.addCleanup(setattr, db, "_DB", original)
        db.init_db()
        self.addCleanup(self._close_db)

    @staticmethod
    def _close_db():
        if db._DB is not None:
            try:
                db._DB.close()
            except Exception:
                pass
            db._DB = None

    def _actions(self):
        return [row[0] for row in db._DB.execute("SELECT action FROM logs ORDER BY id").fetchall()]

    def test_fresh_db_roundtrips_action_logs(self):
        db.write_action_log("start", "Synthetic A", "success", "PID 1234")
        db.write_action_log("stop", "Synthetic A", "failed", "")

        rows = db._DB.execute(
            "SELECT timestamp, action, server, status, details FROM logs ORDER BY id"
        ).fetchall()

        self.assertEqual(2, len(rows))
        timestamp, action, server, status, details = rows[0]
        self.assertRegex(timestamp, r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
        self.assertEqual(("start", "Synthetic A", "success", "PID 1234"), (action, server, status, details))
        self.assertEqual(("stop", "Synthetic A", "failed", ""), rows[1][1:])

    def test_second_init_is_idempotent_and_keeps_rows(self):
        db.write_action_log("start", "Synthetic B", "success", "kept")
        # init_db rebinds db._DB; close the previous handle like a restart would,
        # otherwise Windows keeps the database file locked for the tempdir cleanup.
        db._DB.close()
        db.init_db()
        db._DB.close()
        db.init_db()

        self.assertEqual(["start"], self._actions())

    def test_cleanup_old_logs_respects_retention_boundary(self):
        now = datetime.now()
        fmt = "%Y-%m-%d %H:%M:%S"
        synthetic = (
            ("expired", (now - timedelta(days=7, minutes=1)).strftime(fmt)),
            ("within-retention", (now - timedelta(days=6, hours=23)).strftime(fmt)),
            ("recent", (now - timedelta(minutes=1)).strftime(fmt)),
        )
        for action, timestamp in synthetic:
            db._DB.execute(
                "INSERT INTO logs (timestamp, action, server, status, details) VALUES (?, ?, ?, ?, ?)",
                (timestamp, action, "Synthetic C", "success", ""),
            )
        db._DB.commit()
        db.write_action_log("live", "Synthetic C", "success", "written now")

        db.cleanup_old_logs(7)

        self.assertEqual(["within-retention", "recent", "live"], self._actions())

        db.cleanup_old_logs(1)

        self.assertEqual(["recent", "live"], self._actions())


class FakeProcess:
    """Duck-typed stand-in for a tracked psutil.Process; no real process is touched."""

    def __init__(self, pid=43210, created=123456.0, executable="C:/synthetic/server.exe", running=True):
        self.pid, self.created, self.executable, self.running = pid, created, executable, running

    def is_running(self):
        return self.running

    def create_time(self):
        return self.created

    def exe(self):
        return self.executable


class PidRecoveryTests(unittest.IsolatedAsyncioTestCase):
    """PID cache and crash-recovery semantics without spawning or signalling processes."""

    def setUp(self):
        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        self.base = self._tempdir.name
        self.cache_path = os.path.join(self.base, "server_pids.json")
        for module, name, value in (
            (pidcache, "PID_CACHE", self.cache_path),
            (config_store, "CONFIG_PATH", os.path.join(self.base, "server_config.json")),
            (config_store, "CONFIG_BACKUP_PATH", os.path.join(self.base, "server_config.json.bak")),
            (config_store, "CONFIG_CACHE", None),
            (config_store, "CONFIG_LAST_MODIFIED", 0),
        ):
            patcher = patch.object(module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for mapping in (
            server_manager.server_processes, server_manager.SERVER_PATHS,
            server_manager.SERVER_CONFIGS, runtime_status._STATUS,
            runtime_status._OPERATION_OWNERS, runtime_status._OPERATION_ROOTS,
        ):
            dict_patch = patch.dict(mapping, {}, clear=True)
            dict_patch.start()
            self.addCleanup(dict_patch.stop)

    def test_load_pids_returns_empty_for_missing_or_damaged_cache(self):
        self.assertEqual({}, pidcache.load_pids())
        for raw in ('{"Synthetic": {"pid": 1', "", '"text"', "123", "[1, 2]", "null"):
            with self.subTest(raw=raw):
                with open(self.cache_path, "w", encoding="utf-8") as handle:
                    handle.write(raw)
                self.assertEqual({}, pidcache.load_pids())

    def test_save_pids_keeps_valid_identities_and_drops_unusable_ones(self):
        valid = FakeProcess(pid=4242, created=100.5, executable="C:/synthetic/valid.exe")
        pidcache.save_pids({
            "valid": valid,
            "dead": FakeProcess(pid=4243, running=False),
            "no_executable": FakeProcess(pid=4244, executable=""),
            "nan_created": FakeProcess(pid=4245, created=float("nan")),
            "zero_created": FakeProcess(pid=4246, created=0.0),
        })

        stored = pidcache.load_pids()

        self.assertEqual({"pid": 4242, "created_at": 100.5, "executable": "C:/synthetic/valid.exe"}, stored["valid"])
        self.assertEqual(["valid"], list(stored))
        self.assertTrue(pidcache.matches_process_identity(valid, stored["valid"]))
        self.assertEqual(["server_pids.json"], sorted(os.listdir(self.base)))

    def test_matches_process_identity_rejects_reused_or_incomplete_records(self):
        proc = FakeProcess(pid=4242, created=100.5, executable="C:/synthetic/valid.exe")
        record = {"pid": 4242, "created_at": 100.5, "executable": "C:/synthetic/valid.exe"}
        cases = (
            (record, True),
            ({**record, "created_at": 100.6}, False),   # PID reused by a newer process
            ({**record, "pid": 4243}, False),
            ({**record, "executable": "C:/synthetic/other.exe"}, False),
            ({"pid": 4242}, False),
            ({**record, "pid": True}, False),
            ({**record, "executable": ""}, False),
            ({**record, "created_at": float("inf")}, False),
            ({}, False),
        )
        for candidate, expected in cases:
            with self.subTest(record=candidate):
                self.assertEqual(expected, pidcache.matches_process_identity(proc, candidate))
        self.assertFalse(pidcache.matches_process_identity(
            FakeProcess(pid=4242, created=100.5, executable="C:/synthetic/valid.exe", running=False),
            record,
        ))

    def test_is_server_running_handles_tracked_and_uncertain_processes(self):
        class RaisingProcess(FakeProcess):
            def __init__(self, error):
                super().__init__()
                self.error = error

            def is_running(self):
                raise self.error

        with patch.object(server_manager, "_list_server_related_processes", return_value=[]) as scan:
            server_manager.server_processes["srv"] = FakeProcess(running=True)
            self.assertTrue(server_manager.is_server_running("srv"))
            scan.assert_not_called()

            server_manager.server_processes["srv"] = FakeProcess(running=False)
            self.assertFalse(server_manager.is_server_running("srv"))
            scan.assert_not_called()

            server_manager.server_processes["srv"] = RaisingProcess(psutil.NoSuchProcess(1))
            self.assertFalse(server_manager.is_server_running("srv"))
            scan.assert_not_called()

            server_manager.server_processes["srv"] = RaisingProcess(psutil.AccessDenied(1))
            self.assertTrue(server_manager.is_server_running("srv"))  # conservative when access is denied
            scan.assert_not_called()

        with patch.object(server_manager, "_list_server_related_processes", return_value=[]) as scan:
            server_manager.server_processes["srv"] = FakeProcess(running=False)
            server_manager.SERVER_PATHS["srv"] = self.base
            self.assertFalse(server_manager.is_server_running("srv"))
            scan.assert_called_once()

        with patch.object(server_manager, "_list_server_related_processes", return_value=[FakeProcess()]):
            self.assertTrue(server_manager.is_server_running("srv"))

    async def test_recover_running_servers_ignores_stale_dead_pid_and_logs_failure(self):
        db_patch = patch.object(db, "DB_PATH", os.path.join(self.base, "server_logs.db"))
        db_patch.start()
        self.addCleanup(db_patch.stop)
        original = db._DB
        self.addCleanup(setattr, db, "_DB", original)
        db.init_db()

        def close_db():
            if db._DB is not None:
                db._DB.close()
                db._DB = None

        self.addCleanup(close_db)

        dead_pid = 2 ** 30 - 4
        if psutil.pid_exists(dead_pid):
            self.skipTest("probe PID unexpectedly exists on this host")
        for name in ("srv", "bad", "none", "legacy"):
            server_manager.SERVER_PATHS[name] = self.base
        stale_record = {"pid": dead_pid, "created_at": 123.0, "executable": "C:/synthetic/gone.exe"}
        cache = {
            "srv": stale_record,
            "bad": {"pid": True, "created_at": 1.0, "executable": "x"},
            "none": None,
            "legacy": -5,
            "ghost": stale_record,  # not configured any more
        }
        with patch.object(server_manager, "load_server_paths", Mock()), \
                patch.object(server_manager, "load_pids", return_value=cache):
            await server_manager.recover_running_servers()

        self.assertEqual({}, server_manager.server_processes)
        rows = db._DB.execute("SELECT action, server, status, details FROM logs ORDER BY id").fetchall()
        self.assertEqual(1, len(rows), rows)
        self.assertEqual(("recovery", "srv", "failed"), rows[0][:3])
        self.assertTrue(rows[0][3])

        with patch.object(server_manager, "load_server_paths", Mock()), \
                patch.object(server_manager, "load_pids", return_value={"srv": dead_pid}):
            await server_manager.recover_running_servers()

        self.assertEqual({}, server_manager.server_processes)
        rows = db._DB.execute("SELECT action, server, status FROM logs ORDER BY id").fetchall()
        self.assertEqual([("recovery", "srv", "failed"), ("recovery", "srv", "failed")], rows)

    async def test_server_dying_while_main_is_down_is_not_adopted_and_autostart_starts_fresh(self):
        pid = 43210
        tracked = FakeProcess(pid=pid, created=123456.0, executable="C:/synthetic/server.exe")
        pidcache.save_pids({"srv": tracked})
        self.assertIn("srv", pidcache.load_pids())

        server_manager.SERVER_PATHS["srv"] = self.base
        server_manager.SERVER_CONFIGS["srv"] = {"auto_start": False}

        with patch.object(server_manager, "load_server_paths", Mock()), \
                patch.object(server_manager, "load_server_configs", Mock()), \
                patch.object(server_manager, "write_action_log") as log_mock, \
                patch.object(server_manager.psutil, "Process", side_effect=psutil.NoSuchProcess(pid)):
            # The cached process exited while Main was not running.
            await server_manager.recover_running_servers()
            self.assertEqual({}, server_manager.server_processes)
            self.assertEqual(
                ("recovery", "srv", "failed"),
                log_mock.call_args.args[:3],
            )

            with patch.object(server_manager, "start_server", new=AsyncMock(return_value=True)) as start, \
                    patch.object(server_manager, "_auto_start_done", False):
                await server_manager.auto_start_servers()
            start.assert_not_awaited()

            server_manager.SERVER_CONFIGS["srv"] = {"auto_start": True}
            with patch.object(server_manager, "start_server", new=AsyncMock(return_value=True)) as start, \
                    patch.object(server_manager, "_auto_start_done", False):
                await server_manager.auto_start_servers()
            start.assert_awaited_once_with("srv")

    async def test_auto_start_servers_runs_once_until_forced(self):
        server_manager.SERVER_PATHS["srv"] = self.base
        server_manager.SERVER_CONFIGS["srv"] = {"auto_start": True}
        original_done = server_manager._auto_start_done
        self.addCleanup(setattr, server_manager, "_auto_start_done", original_done)
        server_manager._auto_start_done = False
        with patch.object(server_manager, "load_server_paths", Mock()), \
                patch.object(server_manager, "load_server_configs", Mock()), \
                patch.object(server_manager, "write_action_log") as log_mock, \
                patch.object(server_manager, "start_server", new=AsyncMock(return_value=True)) as start:
            await server_manager.auto_start_servers()
            first_await_count = start.await_count
            first_log_count = log_mock.call_count
            await server_manager.auto_start_servers()
            second_await_count = start.await_count
            second_log_count = log_mock.call_count
            await server_manager.auto_start_servers(force=True)
        self.assertEqual(1, first_await_count)
        self.assertEqual(1, first_log_count)
        self.assertEqual(1, second_await_count)
        self.assertEqual(1, second_log_count)
        self.assertEqual(2, start.await_count)
        self.assertEqual(2, log_mock.call_count)
        start.assert_awaited_with("srv")


class RestBridgeCompatibilityTests(unittest.IsolatedAsyncioTestCase):
    """REST bridge payload defaults and rejection paths; sockets are never opened."""

    def test_empty_snapshot_keeps_documented_payload_shape(self):
        expected_keys = {
            "configured", "enabled", "available", "status",
            "summary", "sections", "errors", "updated_at",
        }
        unconfigured = rest_bridge.empty_snapshot(False, False)
        self.assertEqual(expected_keys, set(unconfigured))
        self.assertEqual({
            "configured": False, "enabled": False, "available": False, "status": "unconfigured",
            "summary": [], "sections": {}, "errors": {}, "updated_at": None,
        }, unconfigured)

        disabled = rest_bridge.empty_snapshot(True, False)
        self.assertEqual("disabled", disabled["status"])
        self.assertTrue(disabled["configured"])
        self.assertFalse(disabled["enabled"])
        self.assertEqual({}, disabled["errors"])

        reasoned = rest_bridge.empty_snapshot(True, True, "synthetic reason")
        self.assertEqual("unconfigured", reasoned["status"])  # status derives from configured/enabled only
        self.assertEqual({"config": "synthetic reason"}, reasoned["errors"])
        self.assertFalse(reasoned["available"])

    async def test_collect_rest_snapshot_short_circuits_without_fetch(self):
        with patch.object(rest_bridge, "_fetch_snapshot", side_effect=AssertionError("fetch must not run")):
            not_configured = await rest_bridge.collect_rest_snapshot("srv", {}, True)
            self.assertEqual(rest_bridge.empty_snapshot(False, False), not_configured)

            malformed = await rest_bridge.collect_rest_snapshot("srv", {"rest_api": "not-a-dict"}, True)
            self.assertEqual(rest_bridge.empty_snapshot(False, False), malformed)

            disabled = await rest_bridge.collect_rest_snapshot("srv", {"rest_api": {"enabled": False}}, True)
            self.assertEqual(rest_bridge.empty_snapshot(True, False), disabled)

            endpoints = {"metrics": "/metrics"}
            stopped = await rest_bridge.collect_rest_snapshot(
                "srv",
                {"rest_api": {"enabled": True, "base_url": "http://127.0.0.1:9", "endpoints": endpoints}},
                running=False,
            )
            self.assertEqual("unconfigured", stopped["status"])
            self.assertEqual({"config": "server is not running"}, stopped["errors"])

            no_base = await rest_bridge.collect_rest_snapshot(
                "srv", {"rest_api": {"enabled": True, "endpoints": endpoints}}, running=True
            )
            self.assertEqual({"config": "base_url missing"}, no_base["errors"])

            no_endpoints = await rest_bridge.collect_rest_snapshot(
                "srv", {"rest_api": {"enabled": True, "base_url": "http://127.0.0.1:9"}}, running=True
            )
            self.assertEqual({"config": "no GET endpoints configured"}, no_endpoints["errors"])

            post_only = await rest_bridge.collect_rest_snapshot(
                "srv",
                {"rest_api": {
                    "enabled": True, "base_url": "http://127.0.0.1:9",
                    "endpoints": {"m": {"method": "POST", "path": "/metrics"}},
                }},
                running=True,
            )
            self.assertEqual({"config": "no GET endpoints configured"}, post_only["errors"])

            poll_filtered = await rest_bridge.collect_rest_snapshot(
                "srv",
                {"rest_api": {
                    "enabled": True, "base_url": "http://127.0.0.1:9",
                    "endpoints": {"m": "/metrics"}, "poll": ["missing"],
                }},
                running=True,
            )
            self.assertEqual({"config": "no GET endpoints configured"}, poll_filtered["errors"])

    async def test_execute_rest_action_rejections_return_messages_without_network(self):
        def config(**overrides):
            base = {
                "enabled": True,
                "base_url": "http://127.0.0.1:9",
                "auth": {"type": "none"},
                "actions": {
                    "enabled": True,
                    "commands": {
                        "save": {"method": "POST", "path": "/save", "arguments": []},
                        "give": {
                            "method": "POST",
                            "path": "/give",
                            "arguments": [
                                {"name": "item", "required": True, "choices": ["wood", "stone"]},
                                {"name": "amount", "required": False, "type": "integer", "minimum": 1, "maximum": 10},
                            ],
                        },
                    },
                },
            }
            base.update(overrides)
            return base

        cases = (
            ({"rest_api": {"enabled": False}}, "save", [], True, "srv: REST API is not enabled"),
            ({}, "save", [], True, "srv: REST API is not enabled"),
            ({"rest_api": config()}, "save", [], False, "srv: server is not running"),
            ({"rest_api": config()}, "unknown", [], True, "srv: API command not allowed (save, give <item> [amount])"),
            ({"rest_api": config(base_url="")}, "save", [], True, "srv: REST API base_url missing"),
            ({"rest_api": config(auth={"type": "basic", "username": "admin"})}, "save", [], True,
             "srv: REST API credentials missing"),
            # The "accepts no arguments" branch is shadowed: extra values hit the
            # "Too many API arguments" guard first (rest_bridge.py:259-260 before :261-262).
            ({"rest_api": config()}, "save", ["extra"], True, "srv: Too many API arguments"),
            ({"rest_api": config()}, "give", [], True, "srv: Missing API argument: item"),
            ({"rest_api": config()}, "give", ["wood", "many"], True, "srv: amount: integer required"),
            ({"rest_api": config()}, "give", ["wood", "99"], True, "srv: amount: must be between 1 and 10"),
            ({"rest_api": config()}, "give", ["dirt"], True, "srv: item: expected one of wood, stone"),
        )
        with patch.object(rest_bridge, "_http_action", side_effect=AssertionError("network must not run")):
            for server_cfg, action, arguments, running, expected in cases:
                with self.subTest(action=action, arguments=arguments, expected=expected):
                    ok, message = await rest_bridge.execute_rest_action("srv", server_cfg, action, arguments, running=running)
                    self.assertFalse(ok)
                    self.assertEqual(expected, message)

    def test_action_argument_coercion_and_description_defaults(self):
        rest_cfg = {
            "enabled": True,
            "actions": {
                "enabled": True,
                "commands": {
                    "Give": {
                        "method": "post",
                        "path": "/give",
                        "arguments": [
                            {"name": "Item", "max_length": 5, "choices": ["wood", "stone"]},
                            {"name": "amount", "required": False, "type": "integer", "minimum": 1, "maximum": 10},
                            {"name": "silent", "required": False, "type": "boolean"},
                            {"name": "Reason", "required": False, "consume_rest": True, "max_length": 20},
                        ],
                    }
                },
            },
        }
        actions = rest_bridge._configured_actions(rest_cfg)
        self.assertEqual(["give"], list(actions))
        action = actions["give"]
        self.assertEqual(("give", "POST", "/give"), (action.key, action.method, action.path))
        self.assertEqual(["item", "amount", "silent", "reason"], [spec["name"] for spec in action.arguments])
        self.assertEqual(
            ["give <item> [amount] [silent] [reason]"],
            rest_bridge.describe_rest_actions({"rest_api": rest_cfg}),
        )

        self.assertEqual({"item": "wood", "amount": 7, "silent": True, "reason": "two words"},
                         rest_bridge._action_body(action, ["wood", "007", "yes", "two", "words"]))
        self.assertEqual({"item": "stone", "silent": False, "reason": "x" * 20},
                         rest_bridge._action_body(action, ["stone", "", "0", "x" * 40]))
        self.assertEqual({"item": "wood"}, rest_bridge._action_body(action, ["wood"]))
        with self.assertRaises(ValueError):
            rest_bridge._action_body(action, ["wood", "11"])
        with self.assertRaises(ValueError):
            rest_bridge._action_body(action, ["wood", "0"])
        with self.assertRaises(ValueError):
            rest_bridge._action_body(action, ["wood", "1", "maybe"])

        self.assertEqual(["metrics", "info"], [endpoint.key for endpoint in rest_bridge._configured_endpoints({
            "endpoints": {
                "metrics": "/metrics",
                "info": {"method": "get", "path": "/info"},
                "skipped": {"method": "POST", "path": "/action"},
                "empty": {"method": "GET", "path": ""},
            }
        })])
        self.assertEqual("secret", rest_bridge._extract_password_from_parameters(
            ["-AdminPassword=secret", "-other"], "adminpassword"))
        self.assertEqual(
            "Basic " + base64.b64encode(b"admin:secret").decode("ascii"),
            rest_bridge._auth_header(
                {"auth": {"username": "admin", "password_from_parameter": "AdminPassword"}},
                {"parameters": ["-AdminPassword=secret"]},
            ),
        )
        self.assertIsNone(rest_bridge._auth_header({"auth": {"type": "none", "username": "a", "password": "b"}}, {}))
        self.assertIsNone(rest_bridge._auth_header({"auth": {}}, {}))
        self.assertIsNone(rest_bridge._auth_header({}, {}))
        self.assertEqual("Basic " + base64.b64encode(b"admin:pw").decode("ascii"),
                         rest_bridge._auth_header({"auth": {"password": "pw"}}, {}))


if __name__ == "__main__":
    unittest.main()
