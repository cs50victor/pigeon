#!/usr/bin/env python3
"""Download and verify a released Codex executable, without a Rust toolchain."""

import argparse
import hashlib
import json
import os
import pathlib
import platform
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]


def fetch(version, candidate=False):
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("Codex binary tests require a numbered stable release")
    machine = {"arm64": "aarch64", "aarch64": "aarch64", "x86_64": "x86_64"}[
        platform.machine()
    ]
    system = {"Darwin": "apple-darwin", "Linux": "unknown-linux-musl"}[
        platform.system()
    ]
    target = f"{machine}-{system}"
    name = f"codex-{target}"
    pins = json.loads((ROOT / "tests/compat/binaries.json").read_text())
    if candidate:
        # A scheduled candidate is not a reviewed compatibility pin. Verify the
        # release's published digest, record it, and never rewrite our pins.
        release = json.loads(
            subprocess.check_output(
                ["gh", "api", f"repos/openai/codex/releases/tags/rust-v{version}"],
                text=True,
            )
        )
        if (
            release["draft"]
            or release["prerelease"]
            or release["tag_name"] != f"rust-v{version}"
        ):
            raise ValueError("Expected a stable Codex release")
        asset = next(a for a in release["assets"] if a["name"] == name + ".tar.gz")
        digest = asset["digest"]
        if version in pins and digest != pins[version][target]:
            raise ValueError("Reviewed release binary checksum changed")
    else:
        digest = pins[version][target]
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest or ""):
        raise ValueError("Release asset has no valid SHA-256 digest")
    destination = ROOT / ".cache/codex-binaries" / version / target
    destination.mkdir(parents=True, exist_ok=True)
    archive = destination / "release.tar.gz"
    if not archive.exists():
        with tempfile.NamedTemporaryFile(dir=destination, delete=False) as temporary:
            try:
                url = f"https://github.com/openai/codex/releases/download/rust-v{version}/{name}.tar.gz"
                with urllib.request.urlopen(url, timeout=60) as response:
                    shutil.copyfileobj(response, temporary)
                temporary.close()
                os.replace(temporary.name, archive)
            finally:
                pathlib.Path(temporary.name).unlink(missing_ok=True)
    with archive.open("rb") as source:
        actual = "sha256:" + hashlib.file_digest(source, "sha256").hexdigest()
    if actual != digest:
        raise ValueError(
            f"Codex {version} archive checksum mismatch: expected {digest}, got {actual}"
        )
    executable = destination / name
    # Re-extract from the verified archive instead of trusting a cached executable.
    with tarfile.open(archive) as bundle:
        member = bundle.getmember(name)
        if not member.isfile():
            raise ValueError("Release executable is not a regular file")
        with bundle.extractfile(member) as source, executable.open("wb") as output:
            shutil.copyfileobj(source, output)
    executable.chmod(0o755)
    reported = subprocess.check_output(
        [str(executable), "--version"], text=True
    ).strip()
    if reported != f"codex-cli {version}":
        raise ValueError(f"Unexpected binary version: {reported}")
    (destination / "verified.json").write_text(
        json.dumps(
            {
                "version": version,
                "target": target,
                "digest": digest,
                "candidate": candidate,
            },
            indent=2,
        )
        + "\n"
    )
    return executable


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--candidate", action="store_true")
    args = parser.parse_args()
    print(fetch(args.version, args.candidate))
