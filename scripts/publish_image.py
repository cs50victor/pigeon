"""Test the exact candidate image, publish its version, and attach immutable evidence."""

import json
import os
import subprocess
import tomllib

from releases import (
    ROOT,
    formatted,
    gh,
    read,
    run,
    version,
    stable_releases,
    release_manifest,
    validate_records,
)


def publish():
    repo = os.environ["GITHUB_REPOSITORY"]
    if os.environ["GITHUB_REF"] != "refs/heads/main":
        raise ValueError("Stable images are published only from main")
    release = tomllib.loads((ROOT / "Cargo.toml").read_text())["package"]["version"]
    version(release)
    image = f"ghcr.io/{repo.lower()}:v{release}"
    tag = f"v{release}"
    # An existing tag may represent a partial publication; never overwrite it.
    refs = run("git", "ls-remote", "--tags", "origin", f"refs/tags/{tag}")
    if refs:
        raise ValueError(f"{tag} already exists; image releases must be immutable")
    published = stable_releases(repo)
    if published:
        latest = max(
            published, key=lambda item: version(item["tag_name"].removeprefix("v"))
        )
        previous = release_manifest(repo, latest)
        if version(release) <= version(previous["pigeon_version"]):
            raise ValueError("New image version must exceed the latest release")
        base = previous["source_revision"]
        # Manual releases have no pull-request base; compare with the published image.
        validate_records(base)
        run("uv", "run", "--python", "3.12", "scripts/migration_guard.py", base)
    run(
        "docker",
        "build",
        "--label",
        f"org.opencontainers.image.source=https://github.com/{repo}",
        "--label",
        f"org.opencontainers.image.revision={os.environ['GITHUB_SHA']}",
        "--tag",
        image,
        ".",
    )
    expected_id = run("docker", "image", "inspect", image, "--format", "{{.Id}}")
    env = dict(os.environ, PIGEON_IMAGE=image)
    subprocess.run(["scripts/start_compat.sh"], env=env, check=True)
    verified = {}
    try:
        for codex in read("tests/compat/pins.json")["compatibility_versions"]:
            subprocess.run(["scripts/compat.sh", codex], env=env, check=True)
            evidence = read(
                f".cache/codex-binaries/{codex}/x86_64-unknown-linux-musl/verified.json"
            )
            if (
                evidence["version"] != codex
                or evidence["target"] != "x86_64-unknown-linux-musl"
                or evidence["digest"]
                != read("tests/compat/binaries.json")[codex][
                    "x86_64-unknown-linux-musl"
                ]
            ):
                raise ValueError(
                    "Publication evidence does not match the tested binary"
                )
            verified[codex] = {
                "binary_sha256": evidence["digest"],
                "run_url": os.environ["PIGEON_RUN_URL"],
            }
        if (
            run("docker", "image", "inspect", image, "--format", "{{.Id}}")
            != expected_id
        ):
            raise ValueError("Candidate image changed during testing")
        # Reserve the version before publishing. A partial failure requires a new
        # version, so a retry cannot replace an image users may already have pulled.
        run("git", "tag", tag, os.environ["GITHUB_SHA"])
        run("git", "push", "origin", f"refs/tags/{tag}")
        subprocess.run(["docker", "push", image], check=True)
        digests = json.loads(
            run(
                "docker", "image", "inspect", image, "--format", "{{json .RepoDigests}}"
            )
        )
        matches = [
            digest
            for digest in digests
            if digest.startswith(f"ghcr.io/{repo.lower()}@sha256:")
        ]
        if len(matches) != 1:
            raise ValueError("Cannot identify the pushed image digest")
        # Pulling by digest checks the same identity used by scheduled compatibility tests.
        subprocess.run(["docker", "pull", matches[0]], check=True)
        if (
            run("docker", "image", "inspect", matches[0], "--format", "{{.Id}}")
            != expected_id
        ):
            raise ValueError("Published image differs from the tested candidate")
        manifest = {
            "pigeon_version": release,
            "image": matches[0],
            "source_revision": os.environ["GITHUB_SHA"],
            "codex": verified,
        }
        path = ROOT / ".cache/release.json"
        path.write_text(formatted(manifest))
        notes = ROOT / ".cache/release-notes.md"
        notes.write_text(
            f"- Image: `{matches[0]}`\n- Verified Codex versions: {', '.join(verified)}.\n- [Release checks]({os.environ['PIGEON_RUN_URL']}).\n"
        )
        gh(
            "release",
            "create",
            tag,
            str(path),
            "--repo",
            repo,
            "--target",
            os.environ["GITHUB_SHA"],
            "--verify-tag",
            "--title",
            f"Pigeon {release}",
            "--notes-file",
            str(notes),
        )
        gh(
            "workflow",
            "run",
            "latest-codex-release.yml",
            "--repo",
            repo,
            "--ref",
            "main",
        )
    finally:
        with open(ROOT / ".cache/release-compose.log", "w") as log:
            subprocess.run(
                ["docker", "compose", "logs", "--no-color"], stdout=log, check=True
            )
        subprocess.run(["docker", "compose", "down", "-v"], check=True)


if __name__ == "__main__":
    publish()
