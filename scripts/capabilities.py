"""Review the board tools exposed by a released Codex binary, without source access."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "tests/compat/capabilities.json"


def semantic(value):
    if isinstance(value, dict):
        return {
            key: semantic(item)
            for key, item in value.items()
            if not (key == "description" and isinstance(item, str))
        }
    if isinstance(value, list):
        return [semantic(item) for item in value]
    return value


def inspect_tools(tools, baseline):
    namespaces = [tool for tool in tools if tool.get("name") == "collaboration"]
    if len(namespaces) != 1 or namespaces[0].get("type") != "namespace":
        raise ValueError("Expected the native collaboration tool namespace")
    actual = {}
    for tool in namespaces[0]["tools"]:
        name = tool["name"]
        if name in actual:
            raise ValueError(f"Duplicate native tool: {name}")
        actual[name] = {
            key: semantic(value) for key, value in tool.items() if key != "description"
        }
    board = baseline["board_tools"]
    unknown = actual.keys() - board.keys() - set(baseline["other_tools"])
    missing = board.keys() - actual.keys()
    changed = {
        name for name in board.keys() & actual.keys() if board[name] != actual[name]
    }
    report = {
        "added": sorted(unknown),
        "removed": sorted(missing),
        "changed": sorted(changed),
    }
    return actual, report


def check(tools, evidence):
    baseline = json.loads(BASELINE.read_text())
    actual, report = inspect_tools(tools, baseline)
    evidence.write_text(
        json.dumps({"tools": actual, "changes": report}, indent=2) + "\n"
    )
    if any(report.values()):
        raise AssertionError(
            f"Native capability changes need review and test coverage: {report}"
        )


def check_coverage(exercised):
    expected = json.loads(BASELINE.read_text())["board_tools"]
    missing = expected.keys() - exercised
    if missing:
        raise AssertionError(
            f"Board tools missing successful native runtime coverage: {sorted(missing)}"
        )
