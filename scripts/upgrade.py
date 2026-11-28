#!/usr/bin/env python3
"""Upgrade a populated database using the previous and current server executables."""
import argparse
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tests"))
import support

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--previous-binary", type=pathlib.Path, required=True)
args = parser.parse_args()
current = support.BINARY
previous = args.previous_binary.resolve()
if not previous.is_file() or previous == current:
    raise SystemExit("Supply a distinct executable built from the previous Pigeon revision")
with support.database() as url:
    support.BINARY = previous
    with support.server(url) as endpoint:
        path, caller, token, payload, post = support.seed(endpoint)
    old_history = support.sql(url, "SELECT version, encode(checksum, 'hex') FROM _sqlx_migrations ORDER BY version").splitlines()
    old_subscriptions = support.sql(url, "SELECT count(*) FROM subscriptions")
    support.BINARY = current
    with support.server(url) as endpoint:
        assert support.http(endpoint, "POST", path + "/call", payload, token) == (200, post)
        status, content = support.http(endpoint, "POST", path + "/call", {
            "caller": caller, "timestamp": None, "method": "read_post", "params": {
                "message_id": post["message_id"], "offset_chars": 0, "limit_chars": 100}}, token)
        assert status == 200 and content["text"] == "Durable content 🦀"
    new_history = support.sql(url, "SELECT version, encode(checksum, 'hex') FROM _sqlx_migrations ORDER BY version").splitlines()
    assert old_history and new_history[:len(old_history)] == old_history
    assert support.sql(url, "SELECT count(*) FROM subscriptions") == old_subscriptions
    assert support.sql(url, "SELECT count(*) FROM posts") == "1"
    print(f"Populated upgrade preserved data and retry identity; {len(new_history) - len(old_history)} migrations applied")
