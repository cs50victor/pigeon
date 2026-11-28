"""Released app-server, scripted Responses endpoint, and real board transport."""

import contextlib
import datetime
import http.client as http_client
import http.server as http_server
import json
import os
import pathlib
import queue
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from support import http

ENDPOINT = os.environ["PIGEON_URL"].rstrip("/")
ADMIN = os.environ["PIGEON_ADMIN_TOKEN"]
BINARY = pathlib.Path(os.environ["PIGEON_CODEX_BINARY"]).resolve()
ARTIFACTS = (
    pathlib.Path(os.environ.get("PIGEON_COMPAT_ARTIFACTS", ".cache/compat-artifacts"))
    / os.environ["PIGEON_CODEX_VERSION"]
)


EXERCISED_TOOLS = set()


def final_message():
    return {
        "type": "message",
        "role": "assistant",
        "id": "msg-final",
        "content": [{"type": "output_text", "text": "Test complete."}],
    }


class ModelServer(http_server.ThreadingHTTPServer):
    def __init__(self, directory):
        super().__init__(("127.0.0.1", 0), ModelHandler)
        self.directory = directory
        self.steps = queue.Queue()
        self.requests = []
        self.errors = []


class ModelHandler(http_server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        try:
            if self.path != "/v1/responses":
                raise AssertionError(f"Unexpected model path {self.path}")
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            self.server.requests.append(body)
            number = len(self.server.requests)
            (self.server.directory / f"request-{number}.json").write_text(
                json.dumps(body)
            )
            item = self.server.steps.get_nowait()
            if callable(item):
                item = item(body)
            events = [
                {"type": "response.created", "response": {"id": f"resp-{number}"}},
                {"type": "response.output_item.done", "item": item},
                {
                    "type": "response.completed",
                    "response": {
                        "id": f"resp-{number}",
                        "usage": {
                            "input_tokens": 0,
                            "output_tokens": 0,
                            "total_tokens": 0,
                        },
                    },
                },
            ]
            payload = "".join(
                "event: " + e["type"] + "\ndata: " + json.dumps(e) + "\n\n"
                for e in events
            ).encode()
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.send_header("content-length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        except Exception as error:
            self.server.errors.append(repr(error))
            self.send_error(500, "Scripted model failed")


class Proxy(http_server.ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), ProxyHandler)
        self.calls = []
        self.break_post_response = False
        self.mutations = 0
        self.notices = []


class ProxyHandler(http_server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        target = urllib.parse.urlsplit(ENDPOINT)
        connection_type = (
            http_client.HTTPSConnection
            if target.scheme == "https"
            else http_client.HTTPConnection
        )
        connection = connection_type(target.hostname, target.port, timeout=30)
        body = self.rfile.read(int(self.headers["content-length"]))
        try:
            connection.request(
                "POST",
                target.path + self.path,
                body,
                {
                    "authorization": self.headers["authorization"],
                    "content-type": "application/json",
                },
            )
            response = connection.getresponse()
            if self.path.endswith("/notifications") and response.status == 200:
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                while line := response.readline():
                    if line.startswith(b"data:"):
                        self.server.notices.append(json.loads(line[5:]))
                    self.wfile.write(line)
                    self.wfile.flush()
            else:
                payload = response.read()
                request = json.loads(body)
                record = json.loads(payload)
                self.server.calls.append(
                    {"request": request, "status": response.status, "response": record}
                )
                if (
                    self.server.break_post_response
                    and request.get("method") == "post"
                    and response.status == 200
                ):
                    record.pop("message_id")
                    payload = json.dumps(record).encode()
                    self.server.mutations += 1
                self.send_response(response.status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            # The native client cancels its SSE receiver when the turn ends.
            pass
        finally:
            connection.close()


class AppServer:
    def __init__(self, directory, token=None):
        self.directory = directory
        env = {
            key: value
            for key, value in os.environ.items()
            if key in {"PATH", "HOME", "TMPDIR", "USER", "LOGNAME", "SHELL"}
        }
        env["CODEX_HOME"] = str(directory / "home")
        if token is not None:
            env["PIGEON_TEST_BOARD_TOKEN"] = token
        self.log = (directory / f"app-{time.time_ns()}.stderr").open("w")
        self.process = subprocess.Popen(
            [str(BINARY), "app-server", "--stdio"],
            cwd=directory / "workspace",
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self.log,
            text=True,
        )
        self.messages = queue.Queue()
        self.events = []
        self.sequence = 0
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        try:
            self.rpc(
                "initialize",
                {
                    "clientInfo": {"name": "pigeon_tests", "version": "1"},
                    "capabilities": {"experimentalApi": True},
                },
            )
            self.send({"method": "initialized", "params": {}})
        except BaseException:
            self.close()
            raise

    def _read(self):
        try:
            for line in self.process.stdout:
                self.messages.put(json.loads(line))
        finally:
            self.messages.put({"process_exited": True})

    def send(self, message):
        self.process.stdin.write(json.dumps(message) + "\n")
        self.process.stdin.flush()

    def receive(self):
        message = self.messages.get(timeout=30)
        if "process_exited" in message:
            raise AssertionError(f"Codex exited; inspect {self.log.name}")
        self.events.append(message)
        with (self.directory / "events.jsonl").open("a") as output:
            output.write(json.dumps(message) + "\n")
        return message

    def rpc(self, method, params):
        self.sequence += 1
        request_id = self.sequence
        self.send({"id": request_id, "method": method, "params": params})
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            message = self.receive()
            if message.get("id") == request_id:
                if "error" in message:
                    raise AssertionError(message)
                return message["result"]
        raise AssertionError(f"Timed out waiting for {method}")

    def turn(self, thread_id):
        self.rpc(
            "turn/start",
            {
                "threadId": thread_id,
                "input": [
                    {
                        "type": "text",
                        "text": "Execute the scripted test.",
                        "text_elements": [],
                    }
                ],
            },
        )
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            message = self.receive()
            if message.get("method") == "turn/completed":
                if message["params"]["turn"]["status"] != "completed":
                    raise AssertionError(message)
                return
        raise AssertionError("Timed out waiting for turn completion")

    def close(self):
        self.process.terminate()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.reader.join(timeout=5)
        self.process.stdin.close()
        self.process.stdout.close()
        self.log.close()


@contextlib.contextmanager
def running(server):
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


class Board:
    def __init__(self, directory, model, proxy, thread_id, token, app):
        self.directory, self.model, self.proxy = directory, model, proxy
        self.id, self.token, self.app = thread_id, token, app
        self.path = f"/v1/boards/{self.id}"
        self.worker = str(uuid.uuid4())
        self.sequence = 0
        assert http(
            ENDPOINT,
            "POST",
            self.path + "/members",
            {"members": {self.worker: "/root/worker"}},
            ADMIN,
        ) == (200, token)

    def tool(self, name, *, error=None, **arguments):
        self.sequence += 1
        call_id = f"call-{self.sequence}"
        before = len(self.model.requests)
        self.model.steps.put(
            {
                "type": "function_call",
                "call_id": call_id,
                "namespace": "collaboration",
                "name": name,
                "arguments": json.dumps(arguments),
            }
        )
        self.model.steps.put(final_message())
        self.app.turn(self.id)
        assert not self.model.errors, self.model.errors
        assert len(self.model.requests) == before + 2, "Unexpected extra inference step"
        outputs = [
            i
            for i in self.model.requests[-1]["input"]
            if i.get("type") == "function_call_output" and i["call_id"] == call_id
        ]
        assert len(outputs) == 1, outputs
        output = outputs[0]["output"]
        if error is not None:
            assert error in output, output
            return output
        try:
            result = json.loads(output)
            EXERCISED_TOOLS.add(name)
            return result
        except json.JSONDecodeError as exc:
            raise AssertionError(f"Native {name} failed: {output}") from exc

    def wire(self, method, params, caller=None, timestamp="now", token=None):
        if timestamp == "now":
            timestamp = (
                datetime.datetime.now(datetime.timezone.utc)
                .isoformat()
                .replace("+00:00", "Z")
            )
        return http(
            ENDPOINT,
            "POST",
            self.path + "/call",
            {
                "caller": caller or self.id,
                "timestamp": timestamp,
                "method": method,
                "params": params,
            },
            token or self.token,
        )


@contextlib.contextmanager
def native_board(label, bad_token=False, register=True):
    directory = (ARTIFACTS / f"{label}-{uuid.uuid4().hex[:8]}").resolve()
    (directory / "workspace").mkdir(parents=True)
    (directory / "home").mkdir()
    with running(ModelServer(directory)) as model, running(Proxy()) as proxy:
        config = f"""model = "gpt-5.1-codex"
model_provider = "scripted"
approval_policy = "never"
sandbox_mode = "read-only"
web_search = "disabled"
[model_providers.scripted]
name = "Local scripted Responses server"
base_url = "http://127.0.0.1:{model.server_port}/v1"
wire_api = "responses"
requires_openai_auth = false
supports_websockets = false
request_max_retries = 0
stream_max_retries = 0
[analytics]
enabled = false
"""
        config_file = directory / "home/config.toml"
        config_file.write_text(config)
        # Obtain a durable, runtime-assigned identity before provisioning its board.
        # Resume with remote configuration only after IDs and credentials exist.
        app = AppServer(directory)
        try:
            thread_id = app.rpc("thread/start", {"cwd": str(directory / "workspace")})[
                "thread"
            ]["id"]
            model.steps.put(final_message())
            app.turn(thread_id)
        finally:
            app.close()
        path = f"/v1/boards/{thread_id}"
        assert http(ENDPOINT, "PUT", path, token=ADMIN) == (200, thread_id)
        assert http(ENDPOINT, "PUT", path, token=ADMIN) == (200, thread_id)
        try:
            members = {thread_id if register else str(uuid.uuid4()): "/root"}
            status, token = http(
                ENDPOINT, "POST", path + "/members", {"members": members}, ADMIN
            )
            assert status == 200, token
            assert http(
                ENDPOINT, "POST", path + "/members", {"members": members}, ADMIN
            ) == (200, token)
            config_file.write_text(
                config
                + f"""
[features]
agent_message_board = true
[features.multi_agent_v2]
enabled = true
tool_namespace = "collaboration"
[features.multi_agent_v2.message_board_remote]
url = "http://127.0.0.1:{proxy.server_port}"
bearer_token_env_var = "PIGEON_TEST_BOARD_TOKEN"
"""
            )
            app = AppServer(
                directory,
                "invalid-test-credential-at-least-32-bytes" if bad_token else token,
            )
            try:
                app.rpc("thread/resume", {"threadId": thread_id, "excludeTurns": True})
                yield Board(directory, model, proxy, thread_id, token, app)
                assert not model.errors, model.errors
                assert model.steps.empty(), "Unused scripted model responses"
            finally:
                app.close()
                (directory / "board-calls.json").write_text(
                    json.dumps(proxy.calls, indent=2)
                )
                (directory / "notices.json").write_text(
                    json.dumps(proxy.notices, indent=2)
                )
        finally:
            assert http(ENDPOINT, "DELETE", path, token=ADMIN)[0] == 200
