"""Performance baseline regressions with generous ceilings.

Run via tests/run_isolated.py only. Every measurement warms up the same code
path first, uses time.perf_counter and compares against a ceiling at least ten
times the observed baseline, so slow CI hosts do not turn this into a flaky
microbenchmark. All files stay inside a TemporaryDirectory of the isolated
workspace; no process, socket or server is started.
"""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import config_store
import db
import security


def _measure(func):
    started = time.perf_counter()
    func()
    return time.perf_counter() - started


def _isolate_environment(case):
    managed = (
        [key for key in os.environ if key.startswith(("DGSM_", "DISCORD_"))]
        + [key for key in ("ENCRYPTION_KEY", "DOMAIN", "ADMIN_CHANNEL") if key in os.environ]
    )
    saved = {key: os.environ.pop(key) for key in managed}

    def restore():
        for key in list(os.environ):
            if key.startswith(("DGSM_", "DISCORD_")) or key in {"ENCRYPTION_KEY", "DOMAIN", "ADMIN_CHANNEL"}:
                os.environ.pop(key, None)
        os.environ.update(saved)

    case.addCleanup(restore)


class EnvMigrationPerformanceTests(unittest.TestCase):
    def setUp(self):
        _isolate_environment(self)
        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        self.env_path = os.path.join(self._tempdir.name, ".env")
        env_patch = patch.object(security, "ENV_PATH", self.env_path)
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def test_env_migration_of_many_legacy_lines_is_bounded(self):
        keys = security.SENSITIVE_KEYS
        lines = ["# synthetic performance .env"]
        expected = {}
        for index in range(1800):
            if index % 9 == 0:
                lines.append(f"# comment {index} " + "c" * 24)
            elif index % 5 == 0:
                lines.append(f"DGSM_EXTRA_{index}=value-{index}")
            else:
                key = keys[index % len(keys)]
                prefix = "export " if index % 4 == 0 else ""
                lines.append(f"{prefix}{key}=value-{index}")
                expected[key] = f"value-{index}"
        self.assertEqual(set(keys), set(expected))
        legacy_text = "\n".join(lines) + "\n"

        def write_legacy():
            with open(self.env_path, "w", encoding="utf-8") as handle:
                handle.write(legacy_text)

        write_legacy()
        security.ensure_env_values()  # warm-up: first real migration
        write_legacy()
        migrate_seconds = _measure(security.ensure_env_values)
        idempotent_seconds = _measure(security.ensure_env_values)

        self.assertLess(migrate_seconds, 5.0, f"migrating {len(lines)} lines took {migrate_seconds:.3f}s")
        self.assertLess(idempotent_seconds, 1.0, f"idempotent re-run took {idempotent_seconds:.3f}s")

        with open(self.env_path, "r", encoding="utf-8") as handle:
            stored_lines = handle.read().splitlines()
        for key in keys:
            matching = [line for line in stored_lines if line.startswith(f"{key}=")]
            self.assertEqual(1, len(matching), (key, matching))
            ciphertext = matching[0].split("=", 1)[1]
            self.assertTrue(ciphertext.startswith("gAAAA"), (key, ciphertext))
            self.assertEqual(expected[key], security.decrypt_value(ciphertext))

    def test_env_line_parsing_is_bounded(self):
        samples = [
            f"export KEY_{index}=value {index}" if index % 3 == 0 else f"KEY_{index}=value-{index}"
            for index in range(20000)
        ]
        for sample in samples[:200]:
            security._split_env_line(sample)

        elapsed = _measure(lambda: [security._split_env_line(sample) for sample in samples])

        self.assertLess(elapsed, 2.0, f"20000 env lines took {elapsed:.3f}s")
        self.assertEqual(("KEY_3", "value 3"), security._split_env_line(samples[3]))

    def test_fernet_roundtrips_are_bounded(self):
        token = security.encrypt_value("synthetic-benchmark-value")
        for _ in range(20):
            security.decrypt_value(token)

        decrypt_seconds = _measure(lambda: [security.decrypt_value(token) for _ in range(2000)])
        encrypt_seconds = _measure(lambda: [security.encrypt_value("synthetic-benchmark-value") for _ in range(2000)])

        self.assertLess(decrypt_seconds, 3.0, f"2000 decrypts took {decrypt_seconds:.3f}s")
        self.assertLess(encrypt_seconds, 3.0, f"2000 encrypts took {encrypt_seconds:.3f}s")


class ConfigStorePerformanceTests(unittest.TestCase):
    def setUp(self):
        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        config_path = os.path.join(self._tempdir.name, "server_config.json")
        for name, value in (
            ("CONFIG_PATH", config_path),
            ("CONFIG_BACKUP_PATH", f"{config_path}.bak"),
            ("CONFIG_CACHE", None),
            ("CONFIG_LAST_MODIFIED", 0),
        ):
            patcher = patch.object(config_store, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.payload = {
            "log_retention_days": 7,
            "server_paths": {
                f"Server {index}": {
                    "app_id": str(1000 + index),
                    "executable": f"srv{index}.exe",
                    "install_dir": f"/srv/synthetic/{index}",
                }
                for index in range(6)
            },
        }
        for _ in range(5):
            config_store.save_config(self.payload)

    def test_config_load_and_save_cycles_are_bounded(self):
        save_seconds = _measure(lambda: [config_store.save_config(self.payload) for _ in range(300)])
        cached_seconds = _measure(lambda: [config_store.load_config() for _ in range(2000)])

        def cold_loads():
            for _ in range(300):
                config_store.CONFIG_CACHE = None
                config_store.load_config()

        cold_seconds = _measure(cold_loads)

        self.assertLess(save_seconds, 20.0, f"300 config saves took {save_seconds:.3f}s")
        self.assertLess(cached_seconds, 3.0, f"2000 cached loads took {cached_seconds:.3f}s")
        self.assertLess(cold_seconds, 5.0, f"300 cold loads took {cold_seconds:.3f}s")
        with open(config_store.CONFIG_PATH, "r", encoding="utf-8") as handle:
            stored = json.load(handle)
        self.assertEqual(6, len(stored["server_paths"]))
        stored_entry = stored["server_paths"]["Server 5"]
        for key, value in self.payload["server_paths"]["Server 5"].items():
            self.assertEqual(value, stored_entry[key], key)


class DatabasePerformanceTests(unittest.TestCase):
    def setUp(self):
        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        db_patch = patch.object(db, "DB_PATH", os.path.join(self._tempdir.name, "server_logs.db"))
        db_patch.start()
        self.addCleanup(db_patch.stop)
        original = db._DB
        self.addCleanup(setattr, db, "_DB", original)
        db.init_db()

        def close_db():
            if db._DB is not None:
                try:
                    db._DB.close()
                except Exception:
                    pass
                db._DB = None

        self.addCleanup(close_db)

    def test_sqlite_action_log_writes_are_bounded(self):
        for _ in range(5):
            db.write_action_log("warmup", "Synthetic", "success", "")

        elapsed = _measure(
            lambda: [db.write_action_log("start", f"Synthetic {index % 5}", "success", "detail " * 10)
                     for index in range(50)]
        )
        db.cleanup_old_logs(7)

        self.assertLess(elapsed, 10.0, f"50 sqlite commits took {elapsed:.3f}s")
        self.assertEqual(55, db._DB.execute("SELECT COUNT(*) FROM logs").fetchone()[0])


if __name__ == "__main__":
    unittest.main()
