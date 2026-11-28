"""Negative controls: prove that the guards reject changed contracts and migrations."""
import copy
import importlib.util
import json
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Guards(unittest.TestCase):
    def test_corrupt_binary_archive_is_rejected_before_execution(self):
        downloader = load("codex_binary")
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            pins = root / "tests/compat/binaries.json"
            pins.parent.mkdir(parents=True)
            pins.write_text(json.dumps({"0.172.0": {"x86_64-unknown-linux-musl": "sha256:" + "0" * 64}}))
            archive = root / ".cache/codex-binaries/0.172.0/x86_64-unknown-linux-musl/release.tar.gz"
            archive.parent.mkdir(parents=True)
            archive.write_bytes(b"deliberately corrupted archive")
            with mock.patch.object(downloader, "ROOT", root), mock.patch.object(downloader.platform, "system", return_value="Linux"), mock.patch.object(downloader.platform, "machine", return_value="x86_64"):
                with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                    downloader.fetch("0.172.0")
            self.assertFalse((archive.parent / "codex-x86_64-unknown-linux-musl").exists())

    def test_binary_capability_changes_and_coverage_require_review(self):
        checker = load("capabilities")
        baseline = checker.baseline_for("0.172.0")
        tools = [{"type": "namespace", "name": "collaboration", "tools": list(baseline["board_tools"].values())}]
        changed = copy.deepcopy(tools)
        changed[0]["tools"][0]["description"] = "Harmless wording edit"
        self.assertFalse(any(checker.inspect_tools(changed, baseline)[1].values()))
        changed[0]["tools"].append({"type": "function", "name": "new_board_operation", "parameters": {}})
        self.assertEqual(checker.inspect_tools(changed, baseline)[1]["added"], ["new_board_operation"])
        changed = copy.deepcopy(tools)
        changed[0]["tools"][0]["parameters"]["required"].append("new_argument")
        self.assertTrue(checker.inspect_tools(changed, baseline)[1]["changed"])
        with self.assertRaisesRegex(AssertionError, "missing successful native"):
            checker.check_coverage(set(), "0.172.0")

    def test_capability_updates_preserve_older_client_baselines(self):
        checker = load("capabilities")
        older = {"board_tools": {"post": {}}, "other_tools": []}
        newer = {"board_tools": {"post": {}, "update_channel": {}}, "other_tools": []}
        with tempfile.TemporaryDirectory() as directory:
            baseline = pathlib.Path(directory) / "capabilities.json"
            baseline.write_text(json.dumps({"0.172.0": older, "0.173.0": newer}))
            with mock.patch.object(checker, "BASELINE", baseline):
                checker.check_coverage({"post"}, "0.172.0")
                self.assertEqual(checker.baseline_for("0.174.0"), newer)
                with self.assertRaisesRegex(AssertionError, "update_channel"):
                    checker.check_coverage({"post"}, "0.173.0")
                with self.assertRaisesRegex(ValueError, "No reviewed"):
                    checker.baseline_for("0.171.0")

    def test_api_field_type_change_is_detected(self):
        checker = load("openapi_check")
        before = {"components": {"schemas": {"Post": {"type": "string"}}}}
        after = {"components": {"schemas": {"Post": {"type": "integer"}}}}
        self.assertTrue(checker.same_contract(before, before))
        self.assertFalse(checker.same_contract(before, after))

    def test_existing_migrations_cannot_be_changed_or_deleted_but_can_be_extended(self):
        guard = load("migration_guard")
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            def git(*args):
                return subprocess.check_output(["git", *args], cwd=root, stderr=subprocess.DEVNULL)
            git("init")
            (root / "migrations").mkdir()
            migration = root / "migrations/0001_init.sql"
            migration.write_text("CREATE TABLE posts(id integer);\n")
            git("add", ".")
            git("-c", "user.name=Pigeon test", "-c", "user.email=test@example.invalid", "commit", "-m", "test: baseline")
            self.assertEqual(guard.changed_migrations("HEAD", root), [])
            (root / "migrations/0002_index.sql").write_text("CREATE INDEX posts_id ON posts(id);\n")
            self.assertEqual(guard.changed_migrations("HEAD", root), [])
            migration.write_text("CREATE TABLE posts(id text);\n")
            self.assertEqual(guard.changed_migrations("HEAD", root), ["migrations/0001_init.sql"])
            migration.unlink()
            self.assertEqual(guard.changed_migrations("HEAD", root), ["migrations/0001_init.sql"])


if __name__ == "__main__":
    unittest.main()
