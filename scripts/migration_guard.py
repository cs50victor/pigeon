#!/usr/bin/env python3
"""Refuse edits, deletion, or renaming of migrations already present in a base commit."""
import argparse
import pathlib
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[1]


def changed_migrations(base, root=ROOT):
    records = subprocess.check_output(
        ["git", "ls-tree", "-r", "--name-only", base, "--", "migrations/"], cwd=root, text=True
    ).splitlines()
    changed = []
    for name in records:
        if not name.endswith(".sql"):
            continue
        original = subprocess.check_output(["git", "show", f"{base}:{name}"], cwd=root)
        current = root / name
        if not current.is_file() or current.read_bytes() != original:
            changed.append(name)
    return changed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", help="Reviewed base commit, usually the PR base SHA")
    args = parser.parse_args()
    changed = changed_migrations(args.base)
    if changed:
        raise SystemExit("Existing migrations must remain unchanged: " + ", ".join(changed))
    print("Existing migrations are unchanged")


if __name__ == "__main__":
    main()
