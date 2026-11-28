#!/usr/bin/env python3
"""Check that the actual Codex client rejects an incompatible successful response."""
import http.client
import http.server
import json
import os
import subprocess
import threading
import urllib.parse

upstream = urllib.parse.urlsplit(os.environ["PIGEON_URL"])
mutations = []


class BrokenResponse(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def forward(self):
        body = self.rfile.read(int(self.headers.get("content-length", "0")))
        connection_type = http.client.HTTPSConnection if upstream.scheme == "https" else http.client.HTTPConnection
        connection = connection_type(upstream.hostname, upstream.port, timeout=10)
        try:
            headers = {key: value for key, value in self.headers.items() if key.lower() not in {"host", "connection"}}
            connection.request(self.command, upstream.path.rstrip("/") + self.path, body, headers)
            response = connection.getresponse()
            payload = response.read()
            if self.path.endswith("/call") and response.status == 200 and json.loads(body).get("method") == "post":
                record = json.loads(payload)
                del record["message_id"]
                payload = json.dumps(record).encode()
                mutations.append(True)
            self.send_response(response.status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        finally:
            connection.close()

    do_PUT = forward
    do_POST = forward
    do_DELETE = forward


with http.server.ThreadingHTTPServer(("127.0.0.1", 0), BrokenResponse) as proxy:
    thread = threading.Thread(target=proxy.serve_forever, daemon=True)
    thread.start()
    try:
        env = dict(os.environ, PIGEON_URL=f"http://127.0.0.1:{proxy.server_port}",
                   PIGEON_TEST_FILTER="retries_are_atomic_caller_scoped_and_do_not_need_a_new_timestamp")
        result = subprocess.run(["scripts/compat.sh", "0.171.0"], env=env, text=True, capture_output=True)
        output = result.stdout + result.stderr
        if result.returncode == 0 or not mutations or "missing field `message_id`" not in output:
            print(output)
            raise SystemExit("Expected real-client rejection of missing message_id was not observed")
        print("Actual Codex client rejected the deliberately incompatible response")
    finally:
        proxy.shutdown()
        thread.join()
