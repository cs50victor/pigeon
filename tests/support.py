"""Disposable PostgreSQL databases and server processes for integration tests."""
import contextlib
import json
import os
import pathlib
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

ROOT = pathlib.Path(__file__).resolve().parents[1]
BINARY = pathlib.Path(os.environ.get("PIGEON_BINARY", ROOT / "target/debug/pigeon")).resolve()
TOKEN = "pigeon-integration-admin-token-for-tests-only"


def sql(url, statement):
    return subprocess.check_output(
        ["psql", url, "-XAt", "-v", "ON_ERROR_STOP=1", "-c", statement], text=True
    ).strip()


@contextlib.contextmanager
def database():
    base = os.environ["DATABASE_URL"]
    name = "pigeon_test_" + uuid.uuid4().hex
    sql(base, f'CREATE DATABASE "{name}"')
    parsed = urllib.parse.urlsplit(base)
    url = urllib.parse.urlunsplit(parsed._replace(path="/" + name))
    try:
        yield url
    finally:
        sql(base, f'DROP DATABASE "{name}" WITH (FORCE)')


def environment(url):
    return dict(os.environ, DATABASE_URL=url, PIGEON_ADMIN_TOKEN=TOKEN)


def migrate(url):
    return subprocess.run([str(BINARY), "migrate"], env=environment(url), text=True, capture_output=True, timeout=30)


def http(endpoint, method, path, payload=None, token=TOKEN):
    data = None if payload is None else json.dumps(payload).encode()
    request = urllib.request.Request(endpoint + path, data=data, method=method,
        headers={"authorization": "Bearer " + token, "content-type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        return error.code, json.load(error)


@contextlib.contextmanager
def server(url):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = dict(environment(url), PIGEON_LISTEN=f"127.0.0.1:{port}")
    with tempfile.TemporaryFile(mode="w+") as log:
        process = subprocess.Popen([str(BINARY), "serve"], env=env, stdout=log, stderr=log)
        endpoint = f"http://127.0.0.1:{port}"
        try:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    log.seek(0)
                    raise AssertionError(f"Server exited before readiness: {log.read()}")
                try:
                    if http(endpoint, "GET", "/health")[0] == 200:
                        break
                except (OSError, ValueError):
                    pass
                time.sleep(0.05)
            else:
                raise AssertionError("Server never became ready")
            yield endpoint
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def seed(endpoint):
    board, caller = str(uuid.uuid4()), str(uuid.uuid4())
    path = f"/v1/boards/{board}"
    assert http(endpoint, "PUT", path) == (200, board)
    status, token = http(endpoint, "POST", path + "/members", {"members": {caller: "/root"}})
    assert status == 200
    payload = {"caller": caller, "timestamp": "2026-11-20T12:00:00Z", "method": "post", "params": {
        "request_id": "durable-call", "destination": {"NewChannel": "durable"},
        "text": "Durable content 🦀", "agents_to_notify": []}}
    status, post = http(endpoint, "POST", path + "/call", payload, token)
    assert status == 200, post
    return path, caller, token, payload, post
