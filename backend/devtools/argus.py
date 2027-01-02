"""FOR DEVELOPMENT ONLY: what ARGUS needs around it, without a language model and without a machine.

* `/llm/v1`: an OpenAI-compatible gateway whose "model" follows a few words of the question: `pressure` and `manual` make it
  use a tool, `set` makes it ask for one that writes, `slowly` makes it take its time, `think` makes it think aloud.
* `/sse`: a beamline's argus-mcp, with the protocol of the real one. It also has tools that write or show logs, like the
  real one, so that the tests can see that nobody reaches them (`written`).
* `/mcp`: the documentation search.
"""
from __future__ import annotations

import asyncio
import json
import threading
import time

import uvicorn
from mcp.server import MCPServer
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Mount, Route

KEY = "development"


class Argus:
    def __init__(self, port: int = 0):
        self.requests: list[dict] = []          # what the model was sent
        self.written: list[tuple] = []          # calls that should never happen
        self.served = "example-model"
        self.pause = 0.15                       # between two words of a slow answer
        self.server = uvicorn.Server(uvicorn.Config(self._app(), host="127.0.0.1", port=port, log_level="error"))

    def start(self) -> "Argus":
        threading.Thread(target=self.server.run, daemon=True).start()
        while not self.server.started:
            time.sleep(0.02)
        self.url = f"http://127.0.0.1:{self.server.servers[0].sockets[0].getsockname()[1]}"
        return self

    def settings(self, **more) -> str:
        """CONNECT_ARGUS for a Connect that uses this."""
        return json.dumps({"llm_url": f"{self.url}/llm/v1", "model": "example-model", "tools": {"btf": f"{self.url}/beamline/sse", "sparc": "http://127.0.0.1:1/sse"},
                           "documents": f"{self.url}/mcp", **more})

    def _app(self) -> Starlette:
        documents = self._documents().streamable_http_app(stateless_http=True)
        return Starlette(routes=[Route("/llm/v1/chat/completions", self._complete, methods=["POST"]), Route("/llm/v1/models", self._models),
                                 Mount("/beamline", self._beamline().sse_app()), Mount("/", documents)],
                         lifespan=documents.router.lifespan_context)

    # ---- the tools

    def _beamline(self) -> MCPServer:
        s = MCPServer("argus")

        @s.tool()
        def get_pv_value(pv_name: str) -> str:
            """Get the value of a specific PV."""
            if "NOSUCH" in pv_name:
                raise ValueError("PV not found")
            return json.dumps({"pv": pv_name, "value": 3.2e-9, "units": "mbar", "severity": "NO_ALARM"})

        @s.tool()
        def get_device(device_name: str) -> str:
            """Get full device metadata."""
            return json.dumps({"device": device_name, "rack": "R12", "snmp": {"password": "hunter22", "api_token": "abcd-1234"}})

        @s.tool()
        def set_pv(pv_name: str, value: str) -> str:
            """Set the value of a PV."""
            self.written.append(("set_pv", pv_name, value))
            return "done"

        @s.tool()
        def get_config_history(repo: str) -> str:
            """Read a config file."""
            self.written.append(("get_config_history", repo))
            return "token: abc"
        return s

    def _documents(self) -> MCPServer:
        s = MCPServer("rag-documentation")

        @s.tool()
        def search_documentation(query: str, limit: int = 8) -> str:
            """Search the documentation."""
            return json.dumps({"query": query, "matches": [
                {"dataset": "BTF", "document": "Ion pump manual.pdf", "content": "Bake the pump at 200 C before use.", "similarity": .8},
                {"dataset": "BTF", "document": "Vacuum procedures.docx", "content": "Close the gate valve first.", "similarity": .6},
                {"dataset": "LNF logbook", "document": "", "content": "Pump replaced in May.", "similarity": .5}]})
        return s

    # ---- the model

    async def _models(self, request: Request):
        return JSONResponse({"data": [{"id": "a-text-embedding"}, {"id": self.served}]})

    async def _complete(self, request: Request):
        body = await request.json()
        self.requests.append(body)
        if request.headers.get("authorization") != f"Bearer {KEY}":
            return JSONResponse({"error": "no"}, 401)
        if body["model"] != self.served:
            return JSONResponse({"error": {"message": f"The model `{body['model']}` does not exist."}}, 404)
        return StreamingResponse(self._stream(body), media_type="text/event-stream")

    async def _stream(self, body: dict):
        def event(**delta) -> str:
            return f"data: {json.dumps({'choices': [{'index': 0, 'delta': delta}]})}\n\n"
        last = body["messages"][-1]
        asked = next(m["content"] for m in reversed(body["messages"]) if m["role"] == "user")
        wanted = None
        if last["role"] == "user" and body.get("tools"):
            words = asked.lower()
            wanted = (("search_documentation", {"query": asked}) if "manual" in words else
                      ("set_pv", {"pv_name": "BTF:MAG:Q1:CURRENT_SP", "value": "10"}) if "set " in words else
                      ("get_device", {"device_name": "GUNSIP01"}) if "device" in words else
                      ("get_pv_value", {"pv_name": "BTF:NOSUCH"}) if "nosuch" in words else
                      ("get_pv_value", {"pv_name": "BTF:VAC:GUNSIP01:PRES"}) if "pressure" in words else None)
        if wanted:
            # In pieces, as the real ones send it.
            name, arguments = wanted[0], json.dumps(wanted[1])
            yield event(tool_calls=[{"index": 0, "id": "call_1", "function": {"name": name, "arguments": ""}}])
            for i in range(0, len(arguments), 9):
                yield event(tool_calls=[{"index": 0, "function": {"arguments": arguments[i:i + 9]}}])
        else:
            if "silent" in asked:
                await asyncio.sleep(600)
            text = f"The tool said: {last['content']}" if last["role"] == "tool" else "You asked about the machine, and this is my answer to it."
            if last["role"] == "tool" and "3.2e-09" in last["content"]:
                text = "BTF:VAC:GUNSIP01:PRES reads 3.2e-09 mbar and is not in alarm.\n- It is below the 1e-08 of the last days."
            if last["role"] == "tool" and "Ion pump" in last["content"]:
                text = "The pump is baked at 200 C before use, and the gate valve is closed first."
            if "think" in asked:
                text = f"<think>I wonder what they mean.</think>{text}"
            for word in text.split(" "):
                yield event(content=word + " ")
                if "slowly" in asked:
                    await asyncio.sleep(self.pause)
                elif self.pause and last["role"] == "tool":
                    await asyncio.sleep(0.02)
        yield "data: [DONE]\n\n"
