"""Negative controls: prove that the guards reject changed contracts and migrations."""
import importlib.util
import pathlib
import subprocess
import tempfile
import tomllib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Guards(unittest.TestCase):
    def test_release_lock_repair_preserves_external_dependencies(self):
        upstream = load("upstream")
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            (root / "client").mkdir()
            (root / "client/src").mkdir()
            (root / "client/src/lib.rs").touch()
            (root / "Cargo.toml").write_text('[workspace]\nmembers = ["client"]\n[workspace.package]\nversion = "0.171.0"\n')
            (root / "client/Cargo.toml").write_text('[package]\nname = "client"\nversion.workspace = true\n')
            external = '\n[[package]]\nname = "external"\nversion = "0.0.0"\nsource = "registry+https://example.invalid"\nchecksum = "unchanged"\n'
            (root / "Cargo.lock").write_text('version = 4\n[[package]]\nname = "client"\nversion = "0.0.0"\n' + external)
            upstream.repair_workspace_versions(root)
            repaired = (root / "Cargo.lock").read_text()
            self.assertIn(external, repaired)
            self.assertEqual(tomllib.loads(repaired)["package"][0]["version"], "0.171.0")
            upstream.repair_workspace_versions(root)
            self.assertEqual((root / "Cargo.lock").read_text(), repaired)

    def test_api_field_type_change_is_detected(self):
        checker = load("openapi_check")
        before = {"components": {"schemas": {"Post": {"type": "string"}}}}
        after = {"components": {"schemas": {"Post": {"type": "integer"}}}}
        self.assertTrue(checker.same_contract(before, before))
        self.assertFalse(checker.same_contract(before, after))

    def test_upstream_source_changes_and_removals_are_detected(self):
        upstream = load("upstream")
        self.assertEqual(upstream.changes({"client": "a"}, {"client": "a"}), [])
        self.assertEqual(upstream.changes({"client": "a", "types": "b"}, {"client": "c"}), ["client", "types"])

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
