"""The committed contracts, written by `python -m app.contract` into contracts/:

    openapi.json          the whole REST API
    field-client.json     the operations ARGUS Field calls; its Dart client is generated from it
    asyncapi.json         the WebSocket, both ways
    messages/*.json       a JSON Schema for each message type and version

A test fails when the program and these files differ, so that a change of the API is seen as one.
"""
from __future__ import annotations

import copy
import json
import os
import sys
from pathlib import Path

ROOT = Path(os.environ.get("CONNECT_CONTRACTS_DIR") or Path(__file__).resolve().parents[2] / "contracts")

FIELD_OPERATIONS = [
    ("get", "/v1/meta"), ("get", "/v1/me"), ("post", "/v1/me/link-code"), ("post", "/v1/me/link"), ("get", "/v1/people"), ("post", "/v1/sync"),
    ("get", "/v1/notifications"), ("post", "/v1/notifications/read"), ("post", "/v1/notifications/{notification_id}/read"),
    ("get", "/v1/channels"), ("post", "/v1/conversations"), ("get", "/v1/channels/{channel_id}"), ("put", "/v1/channels/{channel_id}/me"),
    ("put", "/v1/channels/{channel_id}/read"), ("get", "/v1/channels/{channel_id}/receipts"), ("get", "/v1/channels/{channel_id}/members"),
    ("get", "/v1/channels/{channel_id}/messages"), ("post", "/v1/channels/{channel_id}/messages"), ("post", "/v1/channels/{channel_id}/attachments"),
    ("get", "/v1/messages/{message_id}"), ("patch", "/v1/messages/{message_id}"), ("delete", "/v1/messages/{message_id}"),
    ("put", "/v1/messages/{message_id}/reactions/{emoji}"), ("delete", "/v1/messages/{message_id}/reactions/{emoji}"),
    ("get", "/v1/attachments/{attachment_id}"), ("get", "/v1/timeline"), ("get", "/v1/broadcasts/active"),
    ("get", "/v1/broadcasts/{broadcast_id}"), ("post", "/v1/broadcasts/{broadcast_id}/seen"), ("post", "/v1/broadcasts/{broadcast_id}/acknowledge"),
]


def openapi() -> dict:
    from app.main import app
    return json.loads(json.dumps(app.openapi()))


def field_client(whole: dict) -> dict:
    out = {k: copy.deepcopy(v) for k, v in whole.items() if k not in ("paths", "components")}
    out["info"]["title"] = "ARGUS Connect field-client API"
    out["paths"] = {}
    for method, path in FIELD_OPERATIONS:
        out["paths"].setdefault(path, {})[method] = copy.deepcopy(whole["paths"][path][method])
    # The schemas they use, and those that these use.
    schemas, used, todo = whole["components"]["schemas"], {}, [out["paths"]]
    while todo:
        text = json.dumps(todo.pop())
        for name in schemas:
            if name not in used and f'"#/components/schemas/{name}"' in text:
                used[name] = copy.deepcopy(schemas[name])
                todo.append(used[name])
    out["components"] = {"schemas": dict(sorted(used.items()))}
    return out


def asyncapi() -> dict:
    from pydantic.json_schema import models_json_schema

    from app.realtime import frames
    models = [*frames.CLIENT_FRAMES, *frames.SERVER_FRAMES]
    _, defs = models_json_schema([(m, "serialization") for m in models], ref_template="#/components/schemas/{model}")
    messages = {m.__name__: {"name": m.model_fields["type"].annotation.__args__[0], "summary": (m.__doc__ or "").strip().split("\n")[0],
                             "contentType": "application/json", "payload": {"$ref": f"#/components/schemas/{m.__name__}"}} for m in models}
    channel = {m.__name__: {"$ref": f"#/components/messages/{m.__name__}"} for m in models}
    ref = "#/channels/live/messages/"
    return {
        "asyncapi": "3.0.0",
        "info": {"title": "ARGUS Connect live connection", "version": "1.0.0", "description":
                 "JSON text frames. The client sends `hello` first, calls POST /v1/sync after each `welcome` and `resync`, and pings every "
                 "`heartbeat_seconds`. A frame of a type it does not know is ignored. Close codes: "
                 + "; ".join(f"{k} {v}" for k, v in frames.CLOSE.items()) + "; 1012 the server restarts, connect again."},
        "channels": {"live": {"address": "/v1/ws", "messages": channel}},
        "operations": {
            "clientSends": {"action": "receive", "channel": {"$ref": "#/channels/live"}, "messages": [{"$ref": ref + m.__name__} for m in frames.CLIENT_FRAMES]},
            "serverSends": {"action": "send", "channel": {"$ref": "#/channels/live"}, "messages": [{"$ref": ref + m.__name__} for m in frames.SERVER_FRAMES]},
        },
        "components": {"messages": messages, "schemas": dict(sorted(defs["$defs"].items()))},
    }


def files() -> dict[str, dict]:
    from app.messages.types import TYPES
    whole = openapi()
    out = {"openapi.json": whole, "field-client.json": field_client(whole), "asyncapi.json": asyncapi()}
    for type_, versions in TYPES.items():
        for version, model in versions.items():
            schema = model.model_json_schema()
            out[f"messages/{type_}.v{version}.json"] = {"$schema": "https://json-schema.org/draft/2020-12/schema", "$id": f"argus-connect/{type_}/v{version}",
                                                       **schema, "title": f"{type_} v{version}"}
    return out


def render(content: dict) -> str:
    return json.dumps(content, indent=1, ensure_ascii=False) + "\n"


def differences() -> list[str]:
    made, out = files(), []
    for name, content in made.items():
        path = ROOT / name
        if not path.exists() or path.read_text() != render(content):
            out.append(name)
    return out + [f"messages/{p.name}" for p in (ROOT / "messages").glob("*.json") if f"messages/{p.name}" not in made]


if __name__ == "__main__":
    if "--check" in sys.argv:
        wrong = differences()
        print("\n".join(wrong) or "the contracts are up to date")
        sys.exit(1 if wrong else 0)
    (ROOT / "messages").mkdir(parents=True, exist_ok=True)
    for name, content in files().items():
        (ROOT / name).write_text(render(content))
    print(f"written: {len(files())} files in {ROOT}")
