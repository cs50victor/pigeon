#!/usr/bin/env python3
"""Compare the generated API contract with the reviewed specification."""
import json
import pathlib
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[1]


def same_contract(expected, generated):
    return expected == generated


def main():
    actual = json.loads(subprocess.check_output(
        [str(ROOT / "target/debug/pigeon"), "openapi"], text=True))
    expected = json.loads((ROOT / "openapi.json").read_text())
    if not same_contract(expected, actual):
        raise SystemExit("OpenAPI drift: regenerate openapi.json and review the API change")
    if not actual.get("paths") or not actual.get("components", {}).get("schemas"):
        raise SystemExit("OpenAPI must describe endpoint and data schemas")
    print("Generated OpenAPI matches the reviewed contract")


if __name__ == "__main__":
    main()
