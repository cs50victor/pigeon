"""Policy and reporting regressions without publishing test claims to GitHub."""

import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import releases as r
import publish_image as publisher
import subprocess

REPO = "cs50victor/pigeon"
IMAGE = f"ghcr.io/{REPO}@sha256:" + "a" * 64
DIGESTS = dict.fromkeys(r.TARGETS, "sha256:" + "b" * 64)
CONTEXT = dict(
    repo=REPO,
    codex_version="0.173.0",
    pigeon_version="0.1.1",
    image=IMAGE,
    run_url=f"https://github.com/{REPO}/actions/runs/123",
    tested_revision="c" * 40,
)
VERIFIED = dict(
    version="0.173.0",
    target="x86_64-unknown-linux-musl",
    digest=DIGESTS["x86_64-unknown-linux-musl"],
)


class Releases(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.patch = patch.object(r, "ROOT", self.root)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.write(
            "tests/compat/pins.json",
            {"minimum_codex": "0.172.0", "compatibility_versions": ["0.172.0"]},
        )
        self.write("tests/compat/binaries.json", {"0.172.0": DIGESTS})
        self.write("compatibility.json", {"images": []})
        (self.root / "COMPATIBILITY.md").write_text(
            r.table(r.read("compatibility.json"))
        )

    def write(self, path, value):
        dest = self.root / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(r.formatted(value))

    def apply(self, files):
        for path, contents in files.items():
            (self.root / path).write_text(contents)

    def test_pass_adds_client_to_same_image_and_preserves_backward_checks(self):
        old = dict(CONTEXT, codex_version="0.172.0")
        self.apply(r.success_files(old, DIGESTS, dict(VERIFIED, version="0.172.0")))
        self.apply(r.success_files(CONTEXT, DIGESTS, VERIFIED))
        r.validate_records()
        self.assertEqual(
            r.read("tests/compat/pins.json")["compatibility_versions"],
            ["0.172.0", "0.173.0"],
        )
        images = r.read("compatibility.json")["images"]
        self.assertEqual(len(images), 1)
        self.assertEqual(set(images[0]["codex"]), {"0.172.0", "0.173.0"})

    def test_new_image_does_not_change_previous_image_support(self):
        old = dict(CONTEXT, codex_version="0.172.0", pigeon_version="0.1.0")
        self.apply(r.success_files(old, DIGESTS, dict(VERIFIED, version="0.172.0")))
        before = copy.deepcopy(r.read("compatibility.json")["images"][0])
        new = dict(CONTEXT, image=IMAGE.replace("a" * 64, "d" * 64))
        self.apply(r.success_files(new, DIGESTS, VERIFIED))
        self.assertEqual(r.read("compatibility.json")["images"][0], before)
        r.validate_records()

    def test_bootstrap_never_claims_published_support(self):
        self.apply(
            r.success_files(
                dict(CONTEXT, image="", pigeon_version="candidate"), DIGESTS, VERIFIED
            )
        )
        self.assertEqual(r.read("compatibility.json")["images"], [])
        r.validate_records()

    def test_rejects_replaced_image_version(self):
        self.apply(r.success_files(CONTEXT, DIGESTS, VERIFIED))
        with self.assertRaisesRegex(ValueError, "replaced"):
            r.success_files(
                dict(CONTEXT, image=IMAGE.replace("a" * 64, "d" * 64)),
                DIGESTS,
                VERIFIED,
            )

    def test_rejects_wrong_executed_binary_and_changed_reviewed_checksum(self):
        with self.assertRaisesRegex(ValueError, "Executed binary"):
            r.success_files(CONTEXT, DIGESTS, dict(VERIFIED, version="0.172.0"))
        self.apply(r.success_files(CONTEXT, DIGESTS, VERIFIED))
        other = dict.fromkeys(r.TARGETS, "sha256:" + "d" * 64)
        with self.assertRaisesRegex(ValueError, "checksums changed"):
            r.success_files(
                CONTEXT, other, dict(VERIFIED, digest=other[VERIFIED["target"]])
            )

    def test_rejects_below_minimum(self):
        with self.assertRaisesRegex(ValueError, "below the minimum"):
            r.success_files(
                dict(CONTEXT, codex_version="0.171.0"),
                DIGESTS,
                dict(VERIFIED, version="0.171.0"),
            )

    def test_publication_evidence_adds_all_backward_results(self):
        evidence = {
            "binary_sha256": DIGESTS[VERIFIED["target"]],
            "run_url": CONTEXT["run_url"],
        }
        self.apply(
            r.success_files(
                dict(CONTEXT, release_evidence={"0.172.0": evidence}), DIGESTS, VERIFIED
            )
        )
        self.assertEqual(
            set(r.read("compatibility.json")["images"][0]["codex"]),
            {"0.172.0", "0.173.0"},
        )
        r.validate_records()
        with self.assertRaisesRegex(ValueError, "release evidence"):
            r.success_files(
                dict(CONTEXT, release_evidence={"0.171.0": evidence}), DIGESTS, VERIFIED
            )

    def test_discovery_selects_latest_image_and_skips_existing_record(self):
        stable = [dict(tag_name="v0.1.0"), dict(tag_name="v0.1.1")]
        manifest = dict(pigeon_version="0.1.1", image=IMAGE, codex={})
        with (
            patch.object(
                r,
                "api",
                return_value=dict(
                    tag_name="rust-v0.173.0", draft=False, prerelease=False
                ),
            ),
            patch.object(r, "stable_releases", return_value=stable),
            patch.object(r, "release_manifest", return_value=manifest) as load,
        ):
            self.assertTrue(
                r.resolve(REPO, CONTEXT["run_url"], CONTEXT["tested_revision"])[
                    "needed"
                ]
            )
            self.assertEqual(load.call_args.args[1]["tag_name"], "v0.1.1")
            self.apply(r.success_files(CONTEXT, DIGESTS, VERIFIED))
            self.assertFalse(
                r.resolve(REPO, CONTEXT["run_url"], CONTEXT["tested_revision"])[
                    "needed"
                ]
            )

    def test_discovery_without_image_uses_candidate_and_never_source(self):
        with (
            patch.object(
                r,
                "api",
                return_value=dict(
                    tag_name="rust-v0.173.0", draft=False, prerelease=False
                ),
            ),
            patch.object(r, "stable_releases", return_value=[]),
        ):
            context = r.resolve(REPO, CONTEXT["run_url"], CONTEXT["tested_revision"])
            self.assertTrue(context["needed"])
            self.assertEqual(context["image"], "")

    def test_prereleases_and_drafts_are_excluded(self):
        pages = [
            [
                dict(tag_name="v0.1.0", draft=False, prerelease=False),
                dict(tag_name="v0.2.0", draft=True, prerelease=False),
                dict(tag_name="v0.3.0", draft=False, prerelease=True),
            ]
        ]
        with patch.object(r, "gh", return_value=json.dumps(pages)):
            self.assertEqual(
                [v["tag_name"] for v in r.stable_releases(REPO)], ["v0.1.0"]
            )
        with patch.object(
            r,
            "api",
            return_value=dict(
                tag_name="rust-v0.173.0-alpha.1", draft=False, prerelease=True
            ),
        ):
            with self.assertRaisesRegex(ValueError, "not stable"):
                r.resolve(REPO, CONTEXT["run_url"], CONTEXT["tested_revision"])

    def test_failure_reopens_same_issue_and_never_changes_records(self):
        before = r.read("compatibility.json")
        with (
            patch.object(r, "existing_issue", return_value={"number": 42}),
            patch.object(r, "gh", return_value="{}") as gh,
        ):
            r.report(CONTEXT, "failure", publish=True)
            self.assertIn("repos/cs50victor/pigeon/issues/42", gh.call_args.args)
            self.assertEqual(json.loads(gh.call_args.kwargs["data"])["state"], "open")
        self.assertEqual(r.read("compatibility.json"), before)

    def test_failure_without_previous_issue_creates_one(self):
        with (
            patch.object(r, "existing_issue", return_value=None),
            patch.object(r, "api", return_value={}) as api,
        ):
            r.report(CONTEXT, "failure", publish=True)
            self.assertEqual(api.call_args.args[0], f"repos/{REPO}/issues")
            self.assertIn(r.report_identity(CONTEXT), api.call_args.args[1]["body"])

    def test_existing_pr_is_preserved(self):
        with (
            patch.object(r, "binary_digests", return_value=DIGESTS),
            patch.object(r, "gh", return_value='[{"number": 42}]'),
            patch.object(r, "run") as run,
        ):
            self.assertEqual(
                r.report(CONTEXT, "success", VERIFIED, publish=True),
                {"existing_pr": 42},
            )
            run.assert_not_called()

    def test_failure_identity_is_per_binary_and_image(self):
        self.assertNotEqual(
            r.report_identity(CONTEXT),
            r.report_identity(dict(CONTEXT, image=IMAGE.replace("a" * 64, "d" * 64))),
        )

    def test_backward_matrix_cannot_shrink(self):
        previous = {
            "minimum_codex": "0.172.0",
            "compatibility_versions": ["0.172.0", "0.173.0"],
        }
        with patch.object(
            r, "run", side_effect=["tests/compat/pins.json", json.dumps(previous)]
        ):
            with self.assertRaisesRegex(ValueError, "must not be removed"):
                r.validate_records("c" * 40)

    def test_manifest_wrong_tag_or_mutable_image_fails(self):
        with patch.object(
            r, "gh", return_value=json.dumps(dict(pigeon_version="0.1.1", image=IMAGE))
        ):
            with self.assertRaisesRegex(ValueError, "disagree"):
                r.release_manifest(REPO, {"tag_name": "v0.1.0"})
        with self.assertRaisesRegex(ValueError, "immutable"):
            r.image_reference(f"ghcr.io/{REPO}:latest", REPO)

    def test_publisher_requires_main(self):
        with (
            patch.dict(
                publisher.os.environ,
                {"GITHUB_REPOSITORY": REPO, "GITHUB_REF": "refs/heads/test"},
            ),
            patch.object(publisher, "run") as run,
        ):
            with self.assertRaisesRegex(ValueError, "only from main"):
                publisher.publish()
            run.assert_not_called()

    def test_failed_runtime_prevents_publication(self):
        (self.root / "Cargo.toml").write_text('[package]\nversion="0.1.1"\n')
        (self.root / ".cache").mkdir()

        def command(args, **kwargs):
            if args[0] == "scripts/compat.sh":
                raise subprocess.CalledProcessError(1, args)

        with (
            patch.object(publisher, "ROOT", self.root),
            patch.object(publisher, "stable_releases", return_value=[]),
            patch.object(publisher, "read", side_effect=r.read),
            patch.dict(
                publisher.os.environ,
                {
                    "GITHUB_REPOSITORY": REPO,
                    "GITHUB_REF": "refs/heads/main",
                    "GITHUB_SHA": "c" * 40,
                },
            ),
            patch.object(publisher, "run", side_effect=["", "", "image-id"]) as run,
            patch.object(publisher.subprocess, "run", side_effect=command) as process,
            patch.object(publisher, "gh") as gh,
        ):
            with self.assertRaises(subprocess.CalledProcessError):
                publisher.publish()
            gh.assert_not_called()
            self.assertFalse(any("push" in c.args for c in run.call_args_list))
            self.assertFalse(any("push" in c.args[0] for c in process.call_args_list))

    def test_published_history_failure_prevents_image_build(self):
        (self.root / "Cargo.toml").write_text('[package]\nversion="0.1.1"\n')
        with (
            patch.object(publisher, "ROOT", self.root),
            patch.dict(
                publisher.os.environ,
                {"GITHUB_REPOSITORY": REPO, "GITHUB_REF": "refs/heads/main"},
            ),
            patch.object(publisher, "run", return_value="") as run,
            patch.object(
                publisher, "stable_releases", return_value=[{"tag_name": "v0.1.0"}]
            ),
            patch.object(
                publisher,
                "release_manifest",
                return_value={"pigeon_version": "0.1.0", "source_revision": "c" * 40},
            ),
            patch.object(
                publisher,
                "validate_records",
                side_effect=ValueError("Backward checks removed"),
            ),
        ):
            with self.assertRaisesRegex(ValueError, "Backward checks removed"):
                publisher.publish()
            self.assertEqual(run.call_count, 1)

    def test_publisher_does_not_reuse_existing_version(self):
        (self.root / "Cargo.toml").write_text('[package]\nversion="0.1.1"\n')
        with (
            patch.object(publisher, "ROOT", self.root),
            patch.dict(
                publisher.os.environ,
                {"GITHUB_REPOSITORY": REPO, "GITHUB_REF": "refs/heads/main"},
            ),
            patch.object(publisher, "run", return_value="existing-tag") as run,
        ):
            with self.assertRaisesRegex(ValueError, "immutable"):
                publisher.publish()
            self.assertEqual(run.call_count, 1)

    def test_passing_report_needs_execution_evidence(self):
        with self.assertRaisesRegex(ValueError, "evidence"):
            r.report(CONTEXT, "success")


if __name__ == "__main__":
    unittest.main()
