"""Exercise persistent Compose storage and a separately configured PostgreSQL URL."""
import os
import json
import socket
import subprocess
import time
import uuid
from support import ROOT, TOKEN, http, seed

project = "pigeon_test_" + uuid.uuid4().hex[:12]
with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
env = dict(os.environ, PIGEON_ADMIN_TOKEN=TOKEN, PIGEON_PORT=str(port))
env.pop("DATABASE_URL", None)
command = ["docker", "compose", "-p", project]
endpoint = f"http://127.0.0.1:{port}"


def compose(*args):
    try:
        return subprocess.check_output(command + list(args), cwd=ROOT, env=env, text=True).strip()
    except subprocess.CalledProcessError as error:
        print(error.output[-20000:])
        raise


def ready():
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            if http(endpoint, "GET", "/health")[0] == 200:
                return
        except (OSError, ValueError):
            pass
        time.sleep(0.1)
    raise AssertionError("Replacement container did not become ready")


external_container = project + "_external"
try:
    empty_url = subprocess.check_output(command + ["config", "--format", "json"],
        cwd=ROOT, env=dict(env, DATABASE_URL=""), text=True)
    assert json.loads(empty_url)["services"]["pigeon"]["environment"]["DATABASE_URL"] == "", "An explicitly empty database URL must not select the default database"
    compose("up", "-d", "--build", "--wait")
    path, caller, token, payload, post = seed(endpoint)
    image = subprocess.check_output(["docker", "inspect", "--format", "{{.Image}}", compose("ps", "-q", "pigeon")], text=True).strip()
    compose("rm", "-sf", "pigeon")
    compose("up", "-d", "--no-deps", "--wait", "pigeon")
    assert http(endpoint, "POST", path + "/call", payload, token) == (200, post)
    compose("rm", "-sf", "pigeon")
    # The database now belongs to an independently running container; the new
    # server must use only its explicit URL and retain the same durable board.
    subprocess.run(["docker", "run", "-d", "--name", external_container,
        "--network", project + "_default", "-p", f"127.0.0.1:{port}:8080",
        "-e", "DATABASE_URL=postgres://pigeon:pigeon-local@postgres:5432/pigeon",
        "-e", "PIGEON_ADMIN_TOKEN=" + TOKEN, image], check=True)
    ready()
    assert http(endpoint, "POST", path + "/call", payload, token) == (200, post)
    compose("stop", "postgres")
    status, _ = http(endpoint, "POST", path + "/call", payload, token)
    assert status >= 500, "Database failure must not fall back to another store"
    compose("start", "postgres")
    ready()
    assert http(endpoint, "POST", path + "/call", payload, token) == (200, post)
    print("Compose persistence, replacement, explicit PostgreSQL URL, and outage checks passed")
finally:
    subprocess.run(["docker", "rm", "-f", external_container], capture_output=True)
    compose("down", "-v", "--remove-orphans")
