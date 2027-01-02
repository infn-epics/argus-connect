"""What ARGUS may look at: the beamline's argus-mcp server, and the documentation search.

A beamline's server also has tools that write to the machine (`set_pv`, `apply_magnet_set`, `restart_ioc`...). Connect
offers the model only what is in READS, and refuses to call anything else whatever the model says. It is a list of what is
allowed: a tool that a later version of the server adds is not offered until somebody adds it here.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from contextlib import AsyncExitStack
from typing import Optional

from mcp import Client
from mcp.client.sse import sse_client

from app.config import settings

log = logging.getLogger("connect.argus")

READS = frozenset({
    "get_pv", "get_pv_info", "get_pv_value", "search_pvs", "get_history", "get_alarm_history", "machine_summary", "beamline_status", "list_iocs",
    "list_beamline_devices", "get_device", "device_status", "diagnose_device", "search_documentation", "search_knowledge_base",
    "search_snapshots", "get_snapshot"})
# They only read, and are left out on purpose: files of a repository and logs of programs can hold passwords, and an answer
# here is read by a whole channel. ARGUS in the dashboard, which answers one person, has them.
#     get_config_history, get_logs, search_pod_logs
DOCUMENTS = frozenset({"search_documentation"})
RESULT_CHARS = 12000
SECRET = re.compile(r"(?i)\b([\w-]*(?:token|password|passwd|secret|api[_-]?key))(\"?\s*[:=]\s*\"?)[^\s\",]{4,}")


def _transport(url: str):
    # The beamlines' servers speak SSE, the documentation search streamable HTTP.
    return sse_client(url, timeout=5, sse_read_timeout=90) if url.rstrip("/").endswith("/sse") else url


class Tools:
    """Open for one answer. A server that is away is left out, and `away` says so to the model."""

    def __init__(self, scope: Optional[str]):
        self._urls = [(url, allowed, what) for url, allowed, what in (
            (settings.argus.documents, DOCUMENTS, "the documentation"),
            (settings.argus.tools.get(scope or ""), READS, f"the live data of {(scope or '').upper()}")) if url]
        self._stack = AsyncExitStack()
        self._by_name: dict[str, Client] = {}
        self.offered: list[dict] = []
        self.away: list[str] = []
        self.sources: list[dict] = []

    async def __aenter__(self) -> "Tools":
        for url, allowed, what in self._urls:
            try:
                await self._open(url, allowed)
            except (Exception, asyncio.CancelledError) as e:  # noqa: BLE001: the client ends its own scope by cancelling
                if isinstance(e, asyncio.CancelledError) and asyncio.current_task().cancelling():
                    raise
                log.warning("a tool server does not answer", extra={"server": what, "error": _name(e)})
                self.away.append(what)
        return self

    async def _open(self, url: str, allowed: frozenset[str]) -> None:
        own = AsyncExitStack()
        try:
            async with asyncio.timeout(8):
                client = await own.enter_async_context(Client(_transport(url), mode="legacy", read_timeout_seconds=45, validate_tool_results=False))
                listed = (await client.list_tools()).tools
        except BaseException:
            await _close(own)
            raise
        self._stack.push_async_callback(_close, own)
        for t in listed:
            if t.name in allowed and t.name not in self._by_name:
                self._by_name[t.name] = client
                self.offered.append({"type": "function", "function": {
                    "name": t.name, "description": (t.description or "")[:1500], "parameters": t.input_schema or {"type": "object", "properties": {}}}})

    async def __aexit__(self, *a) -> None:
        await self._stack.aclose()

    async def call(self, name: str, raw: str) -> str:
        """What the tool says, or why there is nothing: in both cases words for the model."""
        client = self._by_name.get(name)
        if client is None:
            log.warning("the model asked for a tool it does not have", extra={"tool": name[:60]})
            return f"There is no tool {name[:60]}. You can only read, with the tools you were given."
        try:
            arguments = json.loads(raw or "{}")
            if not isinstance(arguments, dict):
                raise ValueError
        except ValueError:
            return "The arguments are not a JSON object."
        try:
            async with asyncio.timeout(50):
                result = await client.call_tool(name, arguments)
        except Exception as e:  # noqa: BLE001: the answer goes on without it
            log.warning("a tool failed", extra={"tool": name, "error": _name(e)})
            return f"{name} did not answer. Say that this could not be read."
        text = "\n".join(c.text for c in result.content if getattr(c, "text", None))
        if not result.is_error:
            self._looked_at(name, arguments, text)
        text = SECRET.sub(r"\1\2[hidden]", text)
        return text if len(text) <= RESULT_CHARS else f"{text[:RESULT_CHARS]}\n[The rest was cut: ask for less at a time.]"

    def _looked_at(self, name: str, arguments: dict, text: str) -> None:
        """For the people who read the answer: where it comes from."""
        found = []
        if name in DOCUMENTS:
            try:
                # Some collections do not say which document it was.
                found = list(dict.fromkeys(str(m.get("document") or m["dataset"]) for m in json.loads(text)["matches"]))[:5]
            except (ValueError, KeyError, TypeError, AttributeError):
                pass
        if found:
            new = [{"title": d[:300], "kind": "document"} for d in found]
        else:
            what = ", ".join(", ".join(map(str, v)) if isinstance(v, list) else str(v) for v in arguments.values() if v not in (None, "", [], {}))
            new = [{"title": f"{name.replace('_', ' ')}{': ' if what else ''}{what}"[:200], "kind": "document" if name in DOCUMENTS else "live"}]
        self.sources += [s for s in new if s not in self.sources]


async def _close(stack: AsyncExitStack) -> None:
    try:
        async with asyncio.timeout(3):
            await stack.aclose()
    except (Exception, asyncio.CancelledError) as e:  # noqa: BLE001
        if isinstance(e, asyncio.CancelledError) and asyncio.current_task().cancelling():
            raise
        log.info("a tool server was left without a goodbye", extra={"error": _name(e)})


def _name(e: BaseException) -> str:
    while isinstance(e, BaseExceptionGroup) and e.exceptions:
        e = e.exceptions[0]
    return type(e).__name__
