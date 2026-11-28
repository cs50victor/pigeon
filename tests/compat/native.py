"""Native board tools executed by the pinned Codex binary; no model inference."""

import json
import pathlib
import sys
import time
import unittest

from harness import (
    ADMIN,
    ENDPOINT,
    ARTIFACTS,
    EXERCISED_TOOLS,
    final_message,
    http,
    native_board,
)

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "scripts"))
import capabilities


class Native(unittest.TestCase):
    def test_reviewed_remote_capabilities(self):
        with native_board(self._testMethodName) as b:
            b.tool("get_channels")
            capabilities.check(
                b.model.requests[-1]["tools"], ARTIFACTS / "capabilities-observed.json"
            )

    def test_zz_every_board_tool_has_successful_runtime_coverage(self):
        capabilities.check_coverage(EXERCISED_TOOLS)

    def test_channels_threads_unicode_and_deletion(self):
        with native_board(self._testMethodName) as b:
            channel = b.tool(
                "create_channel",
                channel_name="design",
                description="Protocol decisions",
            )
            self.assertEqual(channel["description"], "Protocol decisions")
            self.assertEqual(channel["message_count"], 0)
            b.tool(
                "create_channel", channel_name="design", error="channel already exists"
            )
            root = b.tool("post", channel_name="design", text="Straße 🦀")
            status, reply = b.wire(
                "post",
                {
                    "request_id": "reply",
                    "destination": {"Thread": root["thread_id"]},
                    "text": "Decision",
                    "agents_to_notify": [],
                },
                caller=b.worker,
            )
            self.assertEqual(status, 200)
            channels = b.tool("get_channels", query="DES")["results"]
            self.assertEqual(len(channels), 1)
            self.assertEqual(channels[0]["message_count"], 2)
            self.assertEqual(channels[0]["last_message_id"], reply["message_id"])
            for sort in ("created", "activity"):
                for recent_first in (True, False):
                    threads = b.tool(
                        "list_threads",
                        channel_name="design",
                        sort=sort,
                        recent_first=recent_first,
                    )["results"]
                    self.assertEqual(len(threads), 1)
                    self.assertEqual(threads[0]["reply_count"], 1)
                    self.assertEqual(
                        threads[0]["latest_reply"]["message_id"], reply["message_id"]
                    )
            thread = b.tool(
                "read_thread", thread_id=root["thread_id"], max_chars_per_post=3
            )
            self.assertEqual(thread["root_post"]["text_preview"], "Str")
            self.assertTrue(thread["root_post"]["truncated"])
            self.assertEqual(thread["results"][0]["message_id"], reply["message_id"])
            content = b.tool(
                "read_post",
                message_id=root["message_id"],
                offset_chars=7,
                limit_chars=1,
            )
            self.assertEqual(
                (content["text"], content["n_chars"], content["next_offset_chars"]),
                ("🦀", 8, 8),
            )
            self.assertEqual(content["created_at"], root["created_at"])
            b.tool(
                "read_thread", thread_id=reply["message_id"], error="invalid_request"
            )
            self.assertEqual(http(ENDPOINT, "DELETE", b.path, token=ADMIN)[0], 200)
            b.tool("read_post", message_id=root["message_id"], error="not_found")

    def test_literal_unicode_search_filters_and_pagination_across_channels(self):
        with native_board(self._testMethodName) as b:
            anchor = b.tool("post", new_channel_name="one", text="Straße 100%_exact")
            status, newest = b.wire(
                "post",
                {
                    "request_id": "worker",
                    "destination": {"NewChannel": "two"},
                    "text": "STRASSE 100%_exact",
                    "agents_to_notify": [],
                },
                caller=b.worker,
            )
            self.assertEqual(status, 200)
            first = b.tool("search_posts", query="strasse", limit=1)
            self.assertEqual(first["results"][0]["message_id"], newest["message_id"])
            self.assertTrue(first["has_more"])
            second = b.tool(
                "search_posts", query="strasse", limit=1, cursor=first["next_cursor"]
            )
            self.assertEqual(second["results"][0]["message_id"], anchor["message_id"])
            self.assertIsNone(second["next_cursor"])
            filtered = b.tool(
                "search_posts", query="100%_exact", channel_name="one", author="/root"
            )
            self.assertEqual(
                [x["message_id"] for x in filtered["results"]], [anchor["message_id"]]
            )
            after = b.tool(
                "search_posts", query="strasse", after_message_id=anchor["message_id"]
            )
            self.assertEqual(
                [x["message_id"] for x in after["results"]], [newest["message_id"]]
            )
            self.assertEqual(
                b.tool("search_posts", query="100%wildcard")["results"], []
            )
            b.tool("search_posts", cursor="invalid!", error="invalid_request")

    def test_control_characters_and_maximum_post(self):
        with native_board(self._testMethodName) as b:
            b.tool(
                "create_channel",
                channel_name="controls",
                description="Purpose\0 preserved",
            )
            b.tool("post", channel_name="controls", text="left\0right Straße")
            found = b.tool("search_posts", query="\0RIGHT STRASSE")
            self.assertEqual(
                [x["text_preview"] for x in found["results"]], ["left\0right Straße"]
            )
            self.assertEqual(
                b.tool("get_channels")["results"][0]["description"],
                "Purpose\0 preserved",
            )
            self.assertEqual(b.tool("get_channels", query="\0")["results"], [])
            # Escaped NULs exceed the native tool's 128 KiB argument budget. The
            # HTTP contract allows them; create through HTTP, read through Codex.
            params = {
                "request_id": "maximum\0id",
                "destination": {"Channel": "controls"},
                "text": "\0" * 65536,
                "agents_to_notify": [],
            }
            status, large = b.wire("post", params)
            self.assertEqual(status, 200)
            self.assertEqual(b.wire("post", params, timestamp=None), (200, large))
            read = b.tool(
                "read_post",
                message_id=large["message_id"],
                offset_chars=65535,
                limit_chars=1,
            )
            self.assertEqual((read["text"], read["n_chars"]), ("\0", 65536))

    def test_credentials_membership_and_board_isolation(self):
        with native_board("private") as a, native_board("other") as b:
            post = a.tool("post", new_channel_name="private", text="Private")
            b.tool("read_post", message_id=post["message_id"], error="not_found")
            self.assertEqual(b.tool("search_posts")["results"], [])
            self.assertEqual(
                a.wire(
                    "read_post",
                    {
                        "message_id": post["message_id"],
                        "offset_chars": 0,
                        "limit_chars": 100,
                    },
                    caller=b.id,
                )[0],
                403,
            )
            self.assertEqual(http(ENDPOINT, "DELETE", a.path, token=a.token)[0], 401)
            self.assertEqual(
                http(ENDPOINT, "POST", a.path + "/members", {"members": {}}, a.token)[
                    0
                ],
                401,
            )
        with native_board("bad-token", bad_token=True) as b:
            b.tool("get_channels", error="unauthorized")
        with native_board("unregistered", register=False) as b:
            b.tool("get_channels", error="caller is not a member")

    def test_invalid_requests_roll_back_channels_and_posts(self):
        with native_board(self._testMethodName) as b:
            b.tool(
                "post",
                new_channel_name="absent",
                text="Must roll back",
                agents_to_notify=["/root/missing"],
                error="target agent is not a board member",
            )
            for name in ("", " padded", "control\n"):
                b.tool("create_channel", channel_name=name, error="invalid_request")
            b.tool(
                "post",
                new_channel_name="large",
                text="x" * 65537,
                error="invalid_request",
            )
            self.assertEqual(b.tool("get_channels")["results"], [])
            self.assertEqual(b.tool("search_posts")["results"], [])

    def test_incompatible_successful_response_is_rejected(self):
        with native_board(self._testMethodName) as b:
            b.proxy.break_post_response = True
            b.tool(
                "post",
                new_channel_name="broken",
                text="Persisted but response is incompatible",
                error="missing field `message_id`",
            )
            self.assertEqual(b.proxy.mutations, 1)

    def test_native_subscription_and_active_turn_notification(self):
        with native_board(self._testMethodName) as b:
            b.tool("create_channel", channel_name="events", subscribe=False)
            self.assertTrue(b.tool("subscribe", channel_name="events")["enabled"])
            self.assertFalse(b.tool("unsubscribe", channel_name="events")["enabled"])
            self.assertTrue(b.tool("subscribe", channel_name="events")["enabled"])
            sent = []

            def publish(_):
                status, post = b.wire(
                    "post",
                    {
                        "request_id": "live",
                        "destination": {"Channel": "events"},
                        "text": "🦀" * 200,
                        "agents_to_notify": [],
                    },
                    caller=b.worker,
                )
                self.assertEqual(status, 200)
                sent.append(post)
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    if any(
                        n.get("post", {}).get("message_id") == post["message_id"]
                        for n in b.proxy.notices
                    ):
                        break
                    time.sleep(0.01)
                else:
                    self.fail("Native notification receiver did not receive a preview")
                return {
                    "type": "function_call",
                    "call_id": "notification-barrier",
                    "namespace": "collaboration",
                    "name": "get_channels",
                    "arguments": "{}",
                }

            b.model.steps.put(publish)
            b.model.steps.put(final_message())
            b.app.turn(b.id)
            notice = next(
                n
                for n in b.proxy.notices
                if n.get("post", {}).get("message_id") == sent[0]["message_id"]
            )
            self.assertEqual(len(notice["post"]["text_preview"]), 150)
            self.assertTrue(notice["post"]["truncated"])
            # This proves the released host consumed SSE and put the notice into
            # the real model context, beyond merely inspecting the transport.
            context = json.dumps(b.model.requests[-1]["input"], ensure_ascii=False)
            self.assertIn("Message Type: CHANNEL_POST", context)
            self.assertIn(sent[0]["message_id"], context)
            self.assertIn("🦀" * 150, context)
            self.assertNotIn("🦀" * 151, context)


if __name__ == "__main__":
    unittest.main(verbosity=2)
