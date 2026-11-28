"""Verify real image upgrades, populated migrations, and refusal of unsafe downgrades."""
import contextlib
import io
import json
import pathlib
import shutil
import subprocess
import tarfile
import tempfile
import time
import tomllib
import uuid

from support import ROOT, TOKEN, http, seed

pins = json.loads((ROOT / "tests/compat/pins.json").read_text())
previous = pins["previous_pigeon"]
revision = previous["revision"]
assert len(revision) == 40 and all(c in "0123456789abcdef" for c in revision)
current_version = tomllib.loads((ROOT / "Cargo.toml").read_text())["package"]["version"]
assert current_version != previous["version"]
prefix = "pigeon_upgrade_" + uuid.uuid4().hex[:12]
database_container, server_container = prefix + "_postgres", prefix + "_server"
volume, network = prefix + "_data", prefix + "_network"
images = [prefix + ":previous", prefix + ":current", prefix + ":fixture"]
database_url = f"postgres://pigeon:pigeon-test-only@{database_container}:5432/pigeon"


def docker(*args, **kwargs):
    return subprocess.check_output(["docker", *args], text=True, **kwargs).strip()


def sql(statement):
    return docker("exec", database_container, "psql", "-U", "pigeon", "-d", "pigeon", "-XAt", "-v", "ON_ERROR_STOP=1", "-c", statement)


def history():
    return sql("SELECT version,encode(checksum,'hex') FROM _sqlx_migrations ORDER BY version").splitlines()


def snapshot():
    records = {}
    for table in ["boards", "members", "channels", "posts", "subscriptions"]:
        # Only the fixture's new field is excluded; every production column is compared.
        value = "to_jsonb(t)-'pigeon_upgrade_probe'" if table == "channels" else "to_jsonb(t)"
        records[table] = sql(f"SELECT ({value})::text FROM {table} t ORDER BY ({value})::text")
    return records


def environment():
    return ["--network", network, "-e", "DATABASE_URL=" + database_url, "-e", "PIGEON_ADMIN_TOKEN=" + TOKEN]


@contextlib.contextmanager
def running(image, expected_migrations, overlap=False):
    migrator = None
    try:
        docker("run", "-d", "--name", server_container, *environment(), "-p", "127.0.0.1::8080", image)
        if overlap:
            migrator = subprocess.Popen(["docker", "run", "--rm", "--name", prefix + "_migrator", *environment(), image, "migrate"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        endpoint = "http://" + docker("port", server_container, "8080/tcp")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if docker("inspect", "--format", "{{.State.Running}}", server_container) != "true":
                raise AssertionError("Server failed: " + docker("logs", server_container))
            try:
                ready = http(endpoint, "GET", "/health")[0] == 200
            except (OSError, ValueError):
                ready = False
            if ready:
                assert len(history()) == expected_migrations, "Server accepted requests before migrations completed"
                break
            time.sleep(0.1)
        else:
            raise AssertionError("Server did not become ready")
        if migrator:
            out, err = migrator.communicate(timeout=30)
            assert migrator.returncode == 0, out + err
        yield endpoint
    finally:
        subprocess.run(["docker", "rm", "-f", server_container, prefix + "_migrator"], capture_output=True)
        if migrator and migrator.poll() is None:
            migrator.communicate(timeout=10)


def verify(endpoint, state):
    path, caller, token, payload, post, reply_payload, reply = state
    assert http(endpoint, "POST", path + "/call", payload, token) == (200, post)
    assert http(endpoint, "POST", path + "/call", reply_payload, token) == (200, reply)
    status, content = http(endpoint, "POST", path + "/call", {
        "caller": caller, "method": "read_post", "params": {
            "message_id": reply["message_id"], "offset_chars": 0, "limit_chars": 100}}, token)
    assert status == 200 and content["text"] == "Reply\0 Straße 🦀"
    assert content["created_at"] == reply["created_at"]
    status, found = http(endpoint, "POST", path + "/call", {
        "caller": caller, "method": "search_posts", "params": {
            "query": "STRASSE", "page": {"limit": 20}, "max_chars_per_post": 100}}, token)
    assert status == 200 and [post["message_id"] for post in found["results"]] == [reply["message_id"]]


def rejected_start(image):
    container = prefix + "_rejected"
    try:
        result = subprocess.run(["docker", "run", "--rm", "--name", container, *environment(), image], capture_output=True, text=True, timeout=20)
        assert result.returncode != 0 and "migration" in result.stderr.lower(), "Image accepted an unsupported or failed migration"
        return result.stderr.lower()
    finally:
        subprocess.run(["docker", "rm", "-f", container], capture_output=True)


try:
    if subprocess.run(["git", "cat-file", "-e", revision + "^{commit}"], cwd=ROOT, capture_output=True).returncode:
        subprocess.run(["git", "fetch", "origin", revision], cwd=ROOT, check=True)
    with tempfile.TemporaryDirectory(prefix="pigeon-upgrade-") as temporary:
        temporary = pathlib.Path(temporary)
        old_source, fixture = temporary / "previous", temporary / "fixture"
        archive = subprocess.check_output(["git", "archive", revision], cwd=ROOT)
        with tarfile.open(fileobj=io.BytesIO(archive)) as source:
            source.extractall(old_source, filter="data")
        fixture.mkdir()
        for name in ["Cargo.toml", "Cargo.lock", "rust-toolchain.toml", "Dockerfile", ".dockerignore", "src", "migrations", ".sqlx"]:
            source = ROOT / name
            if source.is_dir():
                shutil.copytree(source, fixture / name)
            else:
                shutil.copy2(source, fixture / name)
        shutil.copy2(ROOT / "tests/fixtures/0002_upgrade_probe.sql", fixture / "migrations/0002_upgrade_probe.sql")
        for image, source in zip(images, [old_source, ROOT, fixture]):
            subprocess.run(["docker", "build", "--progress=plain", "-t", image, str(source)], check=True)
        for image, version in zip(images[:2], [previous["version"], current_version]):
            assert json.loads(docker("run", "--rm", image, "openapi"))["info"]["version"] == version

    docker("network", "create", network)
    docker("volume", "create", volume)
    docker("run", "-d", "--name", database_container, "--network", network,
           "-e", "POSTGRES_USER=pigeon", "-e", "POSTGRES_PASSWORD=pigeon-test-only", "-e", "POSTGRES_DB=pigeon",
           "-v", volume + ":/var/lib/postgresql/data", "postgres:17")
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        ready = subprocess.run(["docker", "exec", database_container, "pg_isready", "-h", "127.0.0.1", "-U", "pigeon"], capture_output=True).returncode == 0
        if ready:
            break
        time.sleep(0.1)
    else:
        raise AssertionError("PostgreSQL did not become ready")

    with running(images[0], 1) as endpoint:
        path, caller, token, payload, post = seed(endpoint)
        worker = str(uuid.uuid4())
        assert http(endpoint, "POST", path + "/members", {"members": {worker: "/root/worker"}}) == (200, token)
        reply_payload = {"caller": worker, "timestamp": "2026-11-20T12:00:00.123456789Z", "method": "post", "params": {
            "request_id": "reply\0id", "destination": {"Thread": post["thread_id"]}, "text": "Reply\0 Straße 🦀", "agents_to_notify": []}}
        status, reply = http(endpoint, "POST", path + "/call", reply_payload, token)
        assert status == 200
        assert http(endpoint, "POST", path + "/call", {"caller": caller, "method": "set_subscription", "params": {
            "target": {"Thread": post["thread_id"]}, "target_agent": "/root/worker", "change": "Unsubscribe"}}, token)[0] == 200
        state = path, caller, token, payload, post, reply_payload, reply
    original, original_history = snapshot(), history()
    with running(images[1], 1) as endpoint:
        verify(endpoint, state)
        assert snapshot() == original and history() == original_history
    # Force migration 0002 to fail after its first DDL statement. Existing board
    # data and migration history must survive, and the first DDL must roll back.
    sql("ALTER TABLE channels ADD COLUMN pigeon_upgrade_probe text")
    assert "already exists" in rejected_start(images[2])
    assert snapshot() == original and history() == original_history
    assert sql("SELECT to_regclass('pigeon_upgrade_transaction_probe') IS NULL") == "t"
    sql("ALTER TABLE channels DROP COLUMN pigeon_upgrade_probe")
    with running(images[2], 2, overlap=True) as endpoint:
        verify(endpoint, state)
        assert snapshot() == original and history()[:1] == original_history
        assert sql("SELECT bool_and(pigeon_upgrade_probe='migrated') FROM channels") == "t"
        assert sql("SELECT count(*) FROM _sqlx_migrations WHERE version=2 AND success") == "1"
    upgraded_history = history()
    rejected_start(images[0])
    assert snapshot() == original and history() == upgraded_history
    print(f"Image {previous['version']} -> {current_version}: durable state preserved; failed pending migration rolled back; successful migration applied once before readiness; unsupported downgrade refused")
finally:
    subprocess.run(["docker", "rm", "-f", server_container, prefix + "_migrator", prefix + "_rejected", database_container], capture_output=True)
    subprocess.run(["docker", "volume", "rm", volume], capture_output=True)
    subprocess.run(["docker", "network", "rm", network], capture_output=True)
    subprocess.run(["docker", "image", "rm", *images], capture_output=True)
