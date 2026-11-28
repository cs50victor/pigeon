#!/usr/bin/env python3
"""Fetch immutable Codex sources and report changes requiring compatibility review."""
import argparse
import hashlib
import json
import pathlib
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
PINS = ROOT / "tests/compat/pins.json"


def fetch(revision):
    if len(revision) != 40 or any(c not in "0123456789abcdef" for c in revision):
        raise ValueError("Codex revision must be a full commit SHA")
    destination = ROOT / ".cache/codex" / revision
    if destination.exists():
        return destination
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
        temporary = pathlib.Path(temporary)
        archive = temporary / "source.tar.gz"
        urllib.request.urlretrieve(
            f"https://api.github.com/repos/openai/codex/tarball/{revision}", archive
        )
        extracted = temporary / "source"
        with tarfile.open(archive) as source:
            source.extractall(extracted, filter="data")
        entries = list(extracted.iterdir())
        if len(entries) != 1 or not (entries[0] / "codex-rs/Cargo.lock").is_file():
            raise ValueError("Unexpected Codex source archive")
        shutil.move(entries[0], destination)
    return destination


def fingerprint(source, watched):
    records = {}
    for path in watched:
        target = source / "codex-rs" / path
        if not target.exists():
            raise ValueError(f"Missing upstream path: {path}")
        files = sorted(target.rglob("*.rs")) if target.is_dir() else [target]
        for file in files:
            records[str(file.relative_to(source / "codex-rs"))] = hashlib.sha256(
                file.read_bytes()
            ).hexdigest()
    return records


def changes(before, after):
    return sorted(key for key in before.keys() | after.keys() if before.get(key) != after.get(key))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["prepare", "fingerprint", "drift"])
    parser.add_argument("--version")
    parser.add_argument("--revision")
    args = parser.parse_args()
    pins = json.loads(PINS.read_text())
    version = args.version or pins["supported"]
    revision = args.revision or pins["versions"][version]
    source = fetch(revision)
    if args.command == "prepare":
        shutil.copyfile(ROOT / "tests/compat/client.rs", source / "codex-rs/agent-message-board-client/tests/pigeon.rs")
        print(source / "codex-rs")
        return
    actual = fingerprint(source, pins["watched_paths"])
    if args.command == "fingerprint":
        print(json.dumps(actual, indent=2, sort_keys=True))
        return
    baseline = json.loads((ROOT / f"tests/compat/{version}.json").read_text())
    report = {"baseline": pins["versions"][version], "candidate": revision, "changed_paths": changes(baseline, actual)}
    print(json.dumps(report, indent=2))
    if report["changed_paths"]:
        raise SystemExit("Upstream changed: review the protocol and run real-client compatibility tests")


if __name__ == "__main__":
    main()
