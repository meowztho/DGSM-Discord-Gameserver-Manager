"""Regression tests for encrypted .env persistence and runtime base directory lookup.

Run via tests/run_isolated.py only; temporary .env files stay inside the
isolated workspace and real environment secrets are restored after every test.
"""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from cryptography.fernet import Fernet

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import app_paths
import security


class EnvSecurityTests(unittest.TestCase):
    def setUp(self):
        self._saved_env = {
            key: os.environ[key]
            for key in security.SENSITIVE_KEYS
            if key in os.environ
        }
        for key in security.SENSITIVE_KEYS:
            os.environ.pop(key, None)
        self.addCleanup(self._restore_env)

        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        self.env_path = os.path.join(self._tempdir.name, ".env")
        env_patch = patch.object(security, "ENV_PATH", self.env_path)
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def _restore_env(self):
        for key in security.SENSITIVE_KEYS:
            os.environ.pop(key, None)
        os.environ.update(self._saved_env)

    def _write_env(self, *lines):
        with open(self.env_path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")

    def _env_text(self):
        with open(self.env_path, "r", encoding="utf-8") as handle:
            return handle.read()

    def _env_lines_for(self, key):
        prefix = f"{key}="
        return [
            line for line in self._env_text().splitlines()
            if line.strip().startswith(prefix)
        ]

    def _stored_value(self, key):
        lines = self._env_lines_for(key)
        self.assertEqual(len(lines), 1, lines)
        return lines[0].split("=", 1)[1].strip()

    def test_plaintext_is_replaced_by_encrypted_value(self):
        self._write_env(
            "# keep comment",
            "OTHER=keep",
            "DISCORD_TOKEN=plain-token-value",
        )

        result = security.ensure_env_values()

        self.assertEqual(result.get("DISCORD_TOKEN"), "plain-token-value")
        self.assertIn("plain-token-value", result.values())
        stored = self._stored_value("DISCORD_TOKEN")
        self.assertTrue(stored.startswith("gAAAA"))
        self.assertEqual(security.decrypt_value(stored), "plain-token-value")
        text = self._env_text()
        self.assertNotIn("plain-token-value", text)
        self.assertIn("# keep comment", text.splitlines())
        self.assertIn("OTHER=keep", text.splitlines())

    def test_repeated_calls_leave_env_file_unchanged(self):
        self._write_env(
            "# keep comment",
            "OTHER=keep",
            "DISCORD_TOKEN=plain-token-value",
        )
        first = security.ensure_env_values()
        self.assertEqual(first.get("DISCORD_TOKEN"), "plain-token-value")
        content_after_first = self._env_text()
        mtime_after_first = os.stat(self.env_path).st_mtime_ns

        second = security.ensure_env_values()
        self.assertEqual(second.get("DISCORD_TOKEN"), "plain-token-value")
        self.assertEqual(self._env_text(), content_after_first)
        self.assertEqual(os.stat(self.env_path).st_mtime_ns, mtime_after_first)

        os.environ["DISCORD_TOKEN"] = "plain-token-value"
        third = security.ensure_env_values()
        self.assertEqual(third.get("DISCORD_TOKEN"), "plain-token-value")
        self.assertEqual(self._env_text(), content_after_first)
        self.assertEqual(os.stat(self.env_path).st_mtime_ns, mtime_after_first)
        self.assertEqual(len(self._env_lines_for("DISCORD_TOKEN")), 1)
        self.assertNotIn("plain-token-value", content_after_first)

    def test_duplicate_plaintext_and_encrypted_lines_collapse_to_one(self):
        encrypted_channel = security.encrypt_value("chan-1")
        self._write_env(
            "# keep comment",
            "OTHER=keep",
            "DISCORD_TOKEN=duplicate-token",
            f"DISCORD_CHANNEL={encrypted_channel}",
            "DISCORD_TOKEN=duplicate-token",
            f"DISCORD_CHANNEL={encrypted_channel}",
        )

        result = security.ensure_env_values()

        self.assertEqual(result.get("DISCORD_TOKEN"), "duplicate-token")
        self.assertEqual(result.get("DISCORD_CHANNEL"), "chan-1")
        token_value = self._stored_value("DISCORD_TOKEN")
        channel_value = self._stored_value("DISCORD_CHANNEL")
        self.assertTrue(token_value.startswith("gAAAA"))
        self.assertEqual(channel_value, encrypted_channel)
        self.assertEqual(security.decrypt_value(token_value), "duplicate-token")
        self.assertEqual(security.decrypt_value(channel_value), "chan-1")
        text = self._env_text()
        self.assertNotIn("duplicate-token", text)
        self.assertIn("# keep comment", text.splitlines())
        self.assertIn("OTHER=keep", text.splitlines())

    def test_existing_encrypted_value_is_preserved_without_reencrypting(self):
        encrypted_channel = security.encrypt_value("chan-1")
        self._write_env(
            "# keep comment",
            "OTHER=keep",
            f"DISCORD_CHANNEL={encrypted_channel}",
        )
        content_before = self._env_text()
        mtime_before = os.stat(self.env_path).st_mtime_ns

        result = security.ensure_env_values()

        self.assertEqual(result.get("DISCORD_CHANNEL"), "chan-1")
        self.assertEqual(self._stored_value("DISCORD_CHANNEL"), encrypted_channel)
        self.assertEqual(self._env_text(), content_before)
        self.assertEqual(os.stat(self.env_path).st_mtime_ns, mtime_before)
        self.assertNotIn("chan-1", self._env_text())

        second = security.ensure_env_values()
        self.assertEqual(second.get("DISCORD_CHANNEL"), "chan-1")
        self.assertEqual(self._env_text(), content_before)
        self.assertEqual(os.stat(self.env_path).st_mtime_ns, mtime_before)

    def test_environment_value_replaces_outdated_encrypted_value(self):
        old_encrypted = security.encrypt_value("old")
        self._write_env(
            "# keep comment",
            "OTHER=keep",
            f"DISCORD_GUILD={old_encrypted}",
        )

        os.environ["DISCORD_GUILD"] = "new"
        result = security.ensure_env_values()

        self.assertEqual(result.get("DISCORD_GUILD"), "new")
        stored = self._stored_value("DISCORD_GUILD")
        self.assertTrue(stored.startswith("gAAAA"))
        self.assertNotEqual(stored, old_encrypted)
        self.assertEqual(security.decrypt_value(stored), "new")
        text = self._env_text()
        self.assertNotIn("DISCORD_GUILD=new", text)
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            self.assertNotEqual(stripped.split("=", 1)[1].strip(), "new")
        self.assertIn("# keep comment", text.splitlines())
        self.assertIn("OTHER=keep", text.splitlines())

    def test_split_env_line_handles_export_prefix(self):
        self.assertEqual(
            security._split_env_line("export DISCORD_TOKEN=plain"),
            ("DISCORD_TOKEN", "plain"),
        )
        self.assertEqual(
            security._split_env_line("export\tDISCORD_GUILD=y"),
            ("DISCORD_GUILD", "y"),
        )
        self.assertEqual(
            security._split_env_line("exportFOO=bar"),
            ("exportFOO", "bar"),
        )
        self.assertIsNone(security._split_env_line("# export DISCORD_TOKEN=z"))
        self.assertEqual(
            security._split_env_line("DISCORD_TOKEN=plain"),
            ("DISCORD_TOKEN", "plain"),
        )

    def test_exported_plaintext_token_is_replaced_by_encrypted_value(self):
        self._write_env("export DISCORD_TOKEN=plain-export-token")

        result = security.ensure_env_values()

        self.assertEqual(result.get("DISCORD_TOKEN"), "plain-export-token")
        text = self._env_text()
        self.assertNotIn("plain-export-token", text)
        self.assertNotIn("export DISCORD_TOKEN", text)
        lines = text.splitlines()
        self.assertEqual(len(lines), 1, lines)
        self.assertTrue(lines[0].startswith("DISCORD_TOKEN=gAAAA"), lines)
        stored = self._stored_value("DISCORD_TOKEN")
        self.assertEqual(security.decrypt_value(stored), "plain-export-token")

        content_after_first = self._env_text()
        mtime_after_first = os.stat(self.env_path).st_mtime_ns
        second = security.ensure_env_values()
        self.assertEqual(second.get("DISCORD_TOKEN"), "plain-export-token")
        self.assertEqual(self._env_text(), content_after_first)
        self.assertEqual(os.stat(self.env_path).st_mtime_ns, mtime_after_first)

    def test_exported_plaintext_line_overrides_earlier_encrypted_line(self):
        encrypted_one = security.encrypt_value("one")
        self._write_env(
            f"DISCORD_TOKEN={encrypted_one}",
            "export DISCORD_TOKEN=two",
        )

        result = security.ensure_env_values()

        self.assertEqual(result.get("DISCORD_TOKEN"), "two")
        text = self._env_text()
        self.assertNotIn("=two", text)
        self.assertNotIn("export ", text)
        lines = text.splitlines()
        self.assertEqual(len(lines), 1, lines)
        self.assertTrue(lines[0].startswith("DISCORD_TOKEN=gAAAA"), lines)
        self.assertEqual(len(self._env_lines_for("DISCORD_TOKEN")), 1)
        stored = self._stored_value("DISCORD_TOKEN")
        self.assertEqual(security.decrypt_value(stored), "two")

    def test_exported_unmanaged_lines_survive_rewrite(self):
        self._write_env(
            "# keep comment",
            "export OTHER=keep",
            "export DISCORD_CHANNEL=plain-chan",
        )

        result = security.ensure_env_values()

        self.assertEqual(result.get("DISCORD_CHANNEL"), "plain-chan")
        text = self._env_text()
        self.assertNotIn("plain-chan", text)
        self.assertNotIn("export DISCORD_CHANNEL", text)
        self.assertEqual(len(self._env_lines_for("DISCORD_CHANNEL")), 1)
        stored = self._stored_value("DISCORD_CHANNEL")
        self.assertTrue(stored.startswith("gAAAA"))
        self.assertEqual(security.decrypt_value(stored), "plain-chan")
        self.assertEqual(
            text.splitlines(),
            ["# keep comment", "export OTHER=keep", f"DISCORD_CHANNEL={stored}"],
        )

    def _read_key_without_env(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ENCRYPTION_KEY", None)
            return security._read_key_from_envfile()

    def test_read_key_from_envfile_handles_export_prefixes(self):
        key = Fernet.generate_key().decode()
        for line in (
            f"ENCRYPTION_KEY={key}",
            f"export ENCRYPTION_KEY={key}",
            f"export\tENCRYPTION_KEY={key}",
            f"   export   ENCRYPTION_KEY={key}   ",
        ):
            with self.subTest(line=line):
                self._write_env("# keep comment", line)
                self.assertEqual(self._read_key_without_env(), key)

    def test_read_key_from_envfile_skips_non_matching_lines(self):
        self._write_env(
            "# export ENCRYPTION_KEY=commented-out",
            "export ENCRYPTION_KEY_EXTRA=nope",
            "exportENCRYPTION_KEY=nope",
            "exportFOO=bar",
            "ENCRYPTION_KEY_SUFFIX=nope",
            "OTHER=keep",
        )
        self.assertIsNone(self._read_key_without_env())

        os.remove(self.env_path)
        self.assertIsNone(self._read_key_without_env())

    def test_read_key_from_envfile_returns_empty_value_for_empty_assignment(self):
        self._write_env(
            "# export ENCRYPTION_KEY=commented-out",
            "exportFOO=bar",
            "export ENCRYPTION_KEY=",
        )
        self.assertEqual(self._read_key_without_env(), "")

    def test_free_channel_plaintext_is_replaced_by_encrypted_value(self):
        self._write_env(
            "# keep comment",
            "OTHER=keep",
            "DISCORD_FREE_CHANNEL=free-channel-plain",
        )

        result = security.ensure_env_values()

        self.assertEqual(result.get("DISCORD_FREE_CHANNEL"), "free-channel-plain")
        stored = self._stored_value("DISCORD_FREE_CHANNEL")
        self.assertTrue(stored.startswith("gAAAA"))
        self.assertEqual(security.decrypt_value(stored), "free-channel-plain")
        text = self._env_text()
        self.assertNotIn("free-channel-plain", text)
        self.assertIn("# keep comment", text.splitlines())
        self.assertIn("OTHER=keep", text.splitlines())
        self.assertEqual(len(self._env_lines_for("DISCORD_FREE_CHANNEL")), 1)

    def test_free_channel_optional_when_missing(self):
        self._write_env("# keep comment", "OTHER=keep")
        content_before = self._env_text()

        result = security.ensure_env_values()

        self.assertEqual(result.get("DISCORD_FREE_CHANNEL"), "")
        self.assertEqual(self._env_lines_for("DISCORD_FREE_CHANNEL"), [])
        self.assertEqual(self._env_text(), content_before)

    def test_free_channel_duplicates_collapse_to_one_line_with_last_value(self):
        encrypted_older = security.encrypt_value("free-channel-encrypted")
        self._write_env(
            "# keep comment",
            "OTHER=keep",
            "DISCORD_FREE_CHANNEL=free-channel-plain",
            f"DISCORD_FREE_CHANNEL={encrypted_older}",
        )

        result = security.ensure_env_values()

        self.assertEqual(result.get("DISCORD_FREE_CHANNEL"), "free-channel-encrypted")
        stored = self._stored_value("DISCORD_FREE_CHANNEL")
        self.assertEqual(stored, encrypted_older)
        self.assertEqual(security.decrypt_value(stored), "free-channel-encrypted")
        text = self._env_text()
        self.assertNotIn("free-channel-plain", text)
        self.assertEqual(len(self._env_lines_for("DISCORD_FREE_CHANNEL")), 1)
        self.assertIn("# keep comment", text.splitlines())
        self.assertIn("OTHER=keep", text.splitlines())

    def test_free_channel_plaintext_after_encrypted_line_wins(self):
        encrypted_older = security.encrypt_value("free-channel-old")
        self._write_env(
            f"DISCORD_FREE_CHANNEL={encrypted_older}",
            "DISCORD_FREE_CHANNEL=free-channel-new",
        )

        result = security.ensure_env_values()

        self.assertEqual(result.get("DISCORD_FREE_CHANNEL"), "free-channel-new")
        stored = self._stored_value("DISCORD_FREE_CHANNEL")
        self.assertTrue(stored.startswith("gAAAA"))
        self.assertNotEqual(stored, encrypted_older)
        self.assertEqual(security.decrypt_value(stored), "free-channel-new")
        self.assertNotIn("free-channel-new", self._env_text())
        self.assertEqual(len(self._env_lines_for("DISCORD_FREE_CHANNEL")), 1)

    def test_live_shaped_duplicate_blocks_collapse_to_one_encrypted_line_per_key(self):
        self.assertEqual(len(security.SENSITIVE_KEYS), 6)
        old_values = {key: f"old-plain-{key.lower()}" for key in security.SENSITIVE_KEYS}
        latest_values = {key: f"new-value-{key.lower()}" for key in security.SENSITIVE_KEYS}
        final_domain = "final-plain-domain"
        synthetic_env_key = Fernet.generate_key().decode()
        fixture_ciphertexts = {
            key: security.encrypt_value(latest_values[key])
            for key in security.SENSITIVE_KEYS
        }

        lines = [
            "# DGSM managed config",
            f"ENCRYPTION_KEY={synthetic_env_key}",
        ]
        lines.extend(f"{key}={old_values[key]}" for key in security.SENSITIVE_KEYS)
        for key in security.SENSITIVE_KEYS:
            lines.append(f"{key}={fixture_ciphertexts[key]}")
            if key == "DOMAIN":
                lines.append(f"DOMAIN={final_domain}")
        lines.extend([
            "DGSM_WEB_PORT=8080",
            "DGSM_USE_WEB_UI=true",
        ])
        self._write_env(*lines)

        expected = dict(latest_values)
        expected["DOMAIN"] = final_domain

        result = security.ensure_env_values()

        for key in security.SENSITIVE_KEYS:
            with self.subTest(key=key):
                self.assertEqual(result.get(key), expected[key])
                stored = self._stored_value(key)
                self.assertTrue(stored.startswith("gAAAA"), stored)
                self.assertEqual(security.decrypt_value(stored), expected[key])
                if key != "DOMAIN":
                    self.assertEqual(stored, fixture_ciphertexts[key])
        text = self._env_text()
        for value in list(old_values.values()) + list(latest_values.values()) + [final_domain]:
            self.assertNotIn(value, text)
        stored_lines = text.splitlines()
        self.assertEqual(len(stored_lines), 4 + len(security.SENSITIVE_KEYS))
        self.assertEqual(
            stored_lines[:4],
            [
                "# DGSM managed config",
                f"ENCRYPTION_KEY={synthetic_env_key}",
                "DGSM_WEB_PORT=8080",
                "DGSM_USE_WEB_UI=true",
            ],
        )
        for key in security.SENSITIVE_KEYS:
            self.assertEqual(len(self._env_lines_for(key)), 1)

        content_after_first = self._env_text()
        mtime_after_first = os.stat(self.env_path).st_mtime_ns
        second = security.ensure_env_values()
        for key in security.SENSITIVE_KEYS:
            self.assertEqual(second.get(key), expected[key])
        self.assertEqual(self._env_text(), content_after_first)
        self.assertEqual(os.stat(self.env_path).st_mtime_ns, mtime_after_first)


class AppPathsTests(unittest.TestCase):
    def test_runtime_base_dir_is_source_directory_when_not_frozen(self):
        with patch.object(sys, "frozen", False, create=True):
            base_dir = app_paths.runtime_base_dir()

        expected = os.path.dirname(os.path.abspath(app_paths.__file__))
        self.assertEqual(os.path.normcase(base_dir), os.path.normcase(expected))
        self.assertTrue(os.path.isdir(base_dir))
        self.assertTrue(os.path.isfile(os.path.join(base_dir, "app_paths.py")))
        self.assertEqual(os.path.normcase(security.BASE_DIR), os.path.normcase(base_dir))

    def test_runtime_base_dir_prefers_src_beside_frozen_executable(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe_dir = Path(tmp) / "DGSM"
            src_dir = exe_dir / "src"
            src_dir.mkdir(parents=True)
            exe = exe_dir / "DGSM.exe"
            with patch.object(sys, "frozen", True, create=True), \
                    patch.object(sys, "executable", str(exe)), \
                    patch.object(os, "getcwd", return_value=tmp):
                base_dir = app_paths.runtime_base_dir()
        self.assertEqual(os.path.normcase(str(src_dir)), os.path.normcase(base_dir))

    def test_runtime_base_dir_falls_back_to_frozen_executable_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe_dir = Path(tmp) / "DGSM"
            exe_dir.mkdir()
            exe = exe_dir / "DGSM.exe"
            with patch.object(sys, "frozen", True, create=True), \
                    patch.object(sys, "executable", str(exe)), \
                    patch.object(os, "getcwd", return_value=tmp), \
                    patch.object(app_paths.os.path, "isdir", return_value=False):
                base_dir = app_paths.runtime_base_dir()
        self.assertEqual(os.path.normcase(str(exe_dir)), os.path.normcase(base_dir))


if __name__ == "__main__":
    unittest.main()
