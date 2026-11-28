# /// script
# requires-python = ">=3.12"
# dependencies = ["jsonschema==4.25.1"]
# ///
"""Validate real HTTP requests and responses against the generated OpenAPI schemas."""
import contextlib
import copy
import json
import os
import uuid

from jsonschema import Draft202012Validator, ValidationError
from support import ROOT, TOKEN, database, http, server

spec = json.loads((ROOT / "openapi.json").read_text())


def validate(schema, value, document=spec):
    Draft202012Validator(dict(schema, components=document["components"])).validate(value)


@contextlib.contextmanager
def target_server():
    if endpoint := os.environ.get("PIGEON_URL"):
        yield endpoint.rstrip("/"), os.environ["PIGEON_ADMIN_TOKEN"]
    else:
        with database() as url, server(url) as endpoint:
            yield endpoint, TOKEN


with target_server() as (endpoint, admin):
    board, caller = str(uuid.uuid4()), str(uuid.uuid4())
    path = "/v1/boards/" + board

    def request(method, suffix="", payload=None, token=admin, status=200, valid=True):
        operation = spec["paths"]["/v1/boards/{board}" + suffix][method.lower()]
        if valid and "requestBody" in operation:
            validate(operation["requestBody"]["content"]["application/json"]["schema"], payload)
        actual, result = http(endpoint, method, path + suffix, payload, token)
        assert actual == status, (method, suffix, actual, result)
        response = operation["responses"][str(status)]
        if "content" in response:
            validate(response["content"]["application/json"]["schema"], result)
        return result

    request("PUT")
    token = request("POST", "/members", {"members": {caller: "/root"}})

    def call(method, params):
        return request("POST", "/call", {"caller": caller, "timestamp": "2026-11-20T12:00:00.123456789Z", "method": method, "params": params}, token)

    page = {"cursor": None, "limit": 20}
    empty = call("search_posts", {"page": page, "max_chars_per_post": 100})
    # Empty pages and extended post records overlap structurally. A oneOf union
    # wrongly rejects them; prove that this validator catches that regression.
    broken = copy.deepcopy(spec)
    union = broken["components"]["schemas"]["CallResponse"]
    union["oneOf"] = union.pop("anyOf")
    try:
        validate({"$ref": "#/components/schemas/CallResponse"}, empty, broken)
    except ValidationError:
        pass
    else:
        raise AssertionError("Ambiguous oneOf response regression was not detected")

    call("create_channel", {"channel_name": "schema", "subscription": "Subscribe"})
    root = call("post", {"request_id": "root", "destination": {"Channel": "schema"}, "text": "Schema 🦀", "agents_to_notify": []})
    call("post", {"request_id": "reply", "destination": {"Thread": root["thread_id"]}, "text": "Reply", "agents_to_notify": []})
    call("list_channels", {"direction": "NewestFirst", "page": page})
    call("list_threads", {"channel_name": "schema", "sort": "activity", "direction": "OldestFirst", "page": page, "max_chars_per_post": 100})
    call("search_posts", {"page": page, "max_chars_per_post": 100})
    call("read_thread", {"thread_id": root["thread_id"], "page": page, "max_chars_per_post": 100})
    call("read_post", {"message_id": root["message_id"], "offset_chars": 0, "limit_chars": 100})
    call("set_subscription", {"target": {"Channel": "schema"}, "change": "Unsubscribe"})
    request("POST", "/call", {"caller": caller, "method": "raw_sql", "params": {}}, token, status=400, valid=False)
    request("POST", "/members", {"members": {}}, token, status=401)
    request("DELETE")
    request("PUT", status=404)
    print("Actual API requests/responses conform; ambiguous response union is rejected")
