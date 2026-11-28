"""Database lifecycle checks against the built executable, never a mock store."""
import os
import pathlib
import subprocess
import unittest
from support import BINARY, ROOT, database, environment, http, migrate, seed, server, sql


class Runtime(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not BINARY.is_file():
            raise AssertionError("Build the Pigeon executable before running runtime assertions")

    def test_startup_applies_migrations_and_restart_preserves_data_and_retry_identity(self):
        with database() as url:
            with server(url) as endpoint:
                path, caller, token, payload, post = seed(endpoint)
            with server(url) as endpoint:
                self.assertEqual(http(endpoint, "POST", path + "/call", payload, token), (200, post))
                status, result = http(endpoint, "POST", path + "/call", {
                    "caller": caller, "timestamp": None, "method": "read_post", "params": {
                        "message_id": post["message_id"], "offset_chars": 0, "limit_chars": 100}}, token)
                self.assertEqual(status, 200)
                self.assertEqual(result["text"], "Durable content 🦀")
            self.assertEqual(sql(url, "SELECT count(*) FROM _sqlx_migrations WHERE success"),
                             str(len(list((ROOT / "migrations").glob("*.sql")))))

    def test_overlapping_migrations_apply_once(self):
        with database() as url:
            processes = [subprocess.Popen([str(BINARY), "migrate"], env=environment(url),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
            for process in processes:
                out, err = process.communicate(timeout=30)
                self.assertEqual(process.returncode, 0, out + err)
            self.assertEqual(sql(url, "SELECT count(*) = count(DISTINCT version) FROM _sqlx_migrations"), "t")

    def test_modified_applied_migration_refuses_startup_and_preserves_posts(self):
        with database() as url:
            with server(url) as endpoint:
                seed(endpoint)
            before = sql(url, "SELECT count(*) FROM posts")
            sql(url, "UPDATE _sqlx_migrations SET checksum = decode('00', 'hex')")
            result = migrate(url)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("migration", result.stderr.lower())
            self.assertEqual(sql(url, "SELECT count(*) FROM posts"), before)

    def test_newer_schema_is_rejected_without_data_loss(self):
        with database() as url:
            self.assertEqual(migrate(url).returncode, 0)
            sql(url, "CREATE TABLE sentinel (value text); INSERT INTO sentinel VALUES ('keep')")
            sql(url, "INSERT INTO _sqlx_migrations(version, description, success, checksum, execution_time) VALUES (99999999, 'future', true, decode('00', 'hex'), 0)")
            result = migrate(url)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("migration", result.stderr.lower())
            self.assertEqual(sql(url, "SELECT value FROM sentinel"), "keep")

    def test_failed_initial_migration_rolls_back_without_resetting_existing_data(self):
        with database() as url:
            sql(url, "CREATE TABLE boards (sentinel text); INSERT INTO boards VALUES ('keep')")
            result = migrate(url)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(sql(url, "SELECT sentinel FROM boards"), "keep")
            self.assertEqual(sql(url, "SELECT count(*) FROM _sqlx_migrations WHERE success"), "0")
            self.assertEqual(sql(url, "SELECT to_regclass('posts') IS NULL"), "t")

    def test_missing_empty_invalid_and_unreachable_database_fail_without_fallback(self):
        for value in [None, "", "sqlite://local.db", "not-a-url", "postgres://test:test@127.0.0.1:1/missing"]:
            with self.subTest(value=value):
                env = environment(value or "")
                if value is None:
                    env.pop("DATABASE_URL")
                result = subprocess.run([str(BINARY), "serve"], env=env,
                    capture_output=True, text=True, timeout=15)
                self.assertNotEqual(result.returncode, 0)
                self.assertTrue(result.stderr.strip())

    def test_http_rejects_invalid_calls_and_overlarge_bodies_with_json_errors(self):
        with database() as url, server(url) as endpoint:
            path, caller, token, _, _ = seed(endpoint)
            for payload in [
                {"caller": caller, "method": "raw_sql", "params": {}},
                {"caller": caller, "method": "search_posts", "params": {"page": {"limit": 0}}},
                {"caller": caller, "method": "post", "params": {"text": "x" * (513 * 1024)}},
            ]:
                status, error = http(endpoint, "POST", path + "/call", payload, token)
                self.assertGreaterEqual(status, 400)
                self.assertLess(status, 500)
                self.assertIsInstance(error["code"], str)
                self.assertIsInstance(error["message"], str)


if __name__ == "__main__":
    unittest.main()
