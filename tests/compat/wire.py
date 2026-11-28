"""HTTP edge cases the native tool interface cannot express directly."""

import concurrent.futures
import contextlib
import http.client as http_client
import json
import os
import pathlib
import queue
import socket
import sys
import threading
import unittest
import urllib.parse
import uuid

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from support import http

ENDPOINT = os.environ["PIGEON_URL"].rstrip("/")
ADMIN = os.environ["PIGEON_ADMIN_TOKEN"]
NOW = "2026-11-20T12:00:00.123456789Z"


class Board:
    def __init__(self):
        self.id, self.root, self.worker = (str(uuid.uuid4()) for _ in range(3))
        self.path = f"/v1/boards/{self.id}"
        assert http(ENDPOINT, "PUT", self.path, token=ADMIN) == (200, self.id)
        status, self.token = http(
            ENDPOINT,
            "POST",
            self.path + "/members",
            {"members": {self.root: "/root", self.worker: "/root/worker"}},
            ADMIN,
        )
        assert status == 200

    def call(self, method, params, caller=None, timestamp=NOW):
        return http(
            ENDPOINT,
            "POST",
            self.path + "/call",
            {
                "caller": caller or self.root,
                "timestamp": timestamp,
                "method": method,
                "params": params,
            },
            self.token,
        )

    def post(
        self, request_id, destination, text, caller=None, timestamp=NOW, recipients=None
    ):
        return self.call(
            "post",
            {
                "request_id": request_id,
                "destination": destination,
                "text": text,
                "agents_to_notify": recipients or [],
            },
            caller,
            timestamp,
        )

    def close(self):
        assert http(ENDPOINT, "DELETE", self.path, token=ADMIN)[0] == 200


@contextlib.contextmanager
def notifications(board, caller, turn_id):
    target = urllib.parse.urlsplit(ENDPOINT)
    connection_type = (
        http_client.HTTPSConnection
        if target.scheme == "https"
        else http_client.HTTPConnection
    )
    connection = connection_type(target.hostname, target.port, timeout=10)
    connection.request(
        "POST",
        target.path + board.path + "/notifications",
        json.dumps({"caller": caller, "turn_id": turn_id}),
        {"authorization": "Bearer " + board.token, "content-type": "application/json"},
    )
    response = connection.getresponse()
    assert response.status == 200
    events = queue.Queue()

    def read():
        event, data = None, []
        try:
            while line := response.readline().decode():
                if line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    data.append(line[5:].strip())
                elif not line.strip() and event:
                    events.put((event, json.loads("\n".join(data)) if data else None))
                    event, data = None, []
        except (OSError, ValueError, http_client.HTTPException):
            pass

    thread = threading.Thread(target=read, daemon=True)
    thread.start()
    try:
        event, _ = events.get(timeout=5)
        assert event == "ready", event
        yield events
    finally:
        if connection.sock is not None:
            connection.sock.shutdown(socket.SHUT_RDWR)
        thread.join(timeout=5)
        connection.close()


class Wire(unittest.TestCase):
    def setUp(self):
        self.board = Board()
        self.addCleanup(self.board.close)

    def test_concurrent_retries_missing_clock_conflicts_and_caller_scope(self):
        b = self.board
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            requests = [
                pool.submit(b.post, "same-call", {"NewChannel": "retries"}, "Original")
                for _ in range(2)
            ]
            first, retry = [f.result(timeout=10) for f in requests]
        self.assertEqual(first[0], 200)
        self.assertEqual(first, retry)
        self.assertEqual(first[1]["created_at"], NOW)
        self.assertEqual(
            b.post("same-call", {"NewChannel": "retries"}, "Original", timestamp=None),
            first,
        )
        self.assertEqual(
            b.post("same-call", {"NewChannel": "retries"}, "Changed")[0], 400
        )
        self.assertEqual(
            b.post("new-call", {"Channel": "retries"}, "Needs clock", timestamp=None)[
                0
            ],
            400,
        )
        status, other = b.post(
            "same-call", {"Channel": "retries"}, "Other caller", caller=b.worker
        )
        self.assertEqual(status, 200)
        self.assertNotEqual(other["message_id"], first[1]["message_id"])
        status, page = b.call(
            "search_posts", {"page": {"limit": 20}, "max_chars_per_post": 100}
        )
        self.assertEqual(status, 200)
        self.assertEqual(page["n_returned"], 2)

    def test_subscriptions_opt_outs_direct_delivery_and_retry_once(self):
        b = self.board
        self.assertEqual(
            b.call(
                "create_channel",
                {"channel_name": "events", "subscription": "Subscribe"},
            )[0],
            200,
        )
        status, state = b.call(
            "set_subscription",
            {
                "target": {"Channel": "events"},
                "target_agent": "/root/worker",
                "change": "Subscribe",
            },
        )
        self.assertEqual(status, 200)
        self.assertTrue(state["enabled"])
        with notifications(b, b.worker, "turn-1") as events:
            status, root = b.post("root", {"Channel": "events"}, "🦀" * 200)
            self.assertEqual(status, 200)
            event, notice = events.get(timeout=5)
            self.assertEqual(event, "notification")
            self.assertEqual(notice["post"]["message_id"], root["message_id"])
            self.assertEqual(len(notice["post"]["text_preview"]), 150)
            self.assertTrue(notice["post"]["truncated"])
            self.assertEqual(
                b.post("root", {"Channel": "events"}, "🦀" * 200), (200, root)
            )
            self.assertEqual(
                b.call(
                    "set_subscription",
                    {"target": {"Thread": root["thread_id"]}, "change": "Unsubscribe"},
                    caller=b.worker,
                )[0],
                200,
            )
            self.assertEqual(
                b.post(
                    "participate",
                    {"Thread": root["thread_id"]},
                    "Keep opt-out",
                    caller=b.worker,
                )[0],
                200,
            )
            self.assertEqual(
                b.post("quiet", {"Thread": root["thread_id"]}, "No implicit notice")[0],
                200,
            )
            status, sent = b.post(
                "direct",
                {"Thread": root["thread_id"]},
                "Explicit delivery",
                recipients=["/root/worker", "/root/worker", "/root"],
            )
            self.assertEqual(status, 200)
            event, notice = events.get(timeout=5)
            self.assertEqual(event, "notification")
            self.assertEqual(notice["post"]["message_id"], sent["message_id"])
            self.assertEqual(notice["turn_id"], "turn-1")
            with self.assertRaises(queue.Empty):
                events.get(timeout=0.2)
        # Reconnection establishes a new active turn and does not replay previews.
        with notifications(b, b.worker, "turn-2") as events:
            with self.assertRaises(queue.Empty):
                events.get(timeout=0.2)
            _, sent = b.post(
                "next-turn",
                {"Thread": root["thread_id"]},
                "Fresh",
                recipients=["/root/worker"],
            )
            _, notice = events.get(timeout=5)
            self.assertEqual(notice["turn_id"], "turn-2")
            self.assertEqual(notice["post"]["message_id"], sent["message_id"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
