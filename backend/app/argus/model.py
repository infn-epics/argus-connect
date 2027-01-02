"""The language model, behind an OpenAI-compatible gateway: one turn of the conversation, as it is being written."""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Callable

import httpx

from app.config import settings

log = logging.getLogger("connect.argus")
# What a gateway lists and cannot hold a conversation.
NOT_CHAT = re.compile(r"embed|rerank|whisper|speech|moderation|guard|(^|[-_/])(tts|stt|asr|clip)([-_]|$)", re.IGNORECASE)
# Some models think aloud, or write a call to a tool as text.
ASIDE = re.compile(r"<(think|tool_call|function_call)>.*?(</\1>|$)", re.DOTALL | re.IGNORECASE)


class ModelAway(Exception):
    """Its words are for the person who asked."""


def clean(text: str) -> str:
    return ASIDE.sub("", text).strip()


@dataclass
class Turn:
    text: str = ""
    calls: list[dict] = field(default_factory=list)         # {"id", "name", "arguments"}


class Model:
    """Open for one answer."""

    def __init__(self) -> None:
        self.name = settings.argus.model
        self._http = httpx.AsyncClient(
            base_url=settings.argus.llm_url, headers={"Authorization": f"Bearer {settings.argus.key}"} if settings.argus.key else {},
            proxy=settings.argus.proxy or None, trust_env=False, timeout=httpx.Timeout(60, connect=10))

    async def __aenter__(self) -> "Model":
        return self

    async def __aexit__(self, *a) -> None:
        await self._http.aclose()

    async def turn(self, messages: list[dict], tools: list[dict], written: Callable[[str], None]) -> Turn:
        try:
            try:
                return await self._turn(messages, tools, written)
            except httpx.HTTPStatusError as e:
                # Gateways replace their models without notice.
                if e.response.status_code not in (400, 404) or not await self._other():
                    raise
                return await self._turn(messages, tools, written)
        except httpx.HTTPStatusError as e:
            log.error("the language model refused", extra={"status": e.response.status_code, "model": self.name})
            raise ModelAway("the language model refused the question" if e.response.status_code == 400 else "the language model is not available now") from e
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
            log.error("the language model does not answer", extra={"error": type(e).__name__, "model": self.name})
            raise ModelAway("the language model does not answer now") from e

    async def _other(self) -> bool:
        """Another model, when the one we ask for is gone."""
        try:
            r = await self._http.get("/models")
            r.raise_for_status()
            there = sorted(str(m.get("id") or "") for m in r.json()["data"])
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
            return False
        others = [m for m in there if m and not NOT_CHAT.search(m)]
        if self.name in there or not others:
            return False
        log.warning("the model is not served any more, another one is used", extra={"model": self.name, "instead": others[0]})
        self.name = others[0]
        return True

    async def _turn(self, messages: list[dict], tools: list[dict], written: Callable[[str], None]) -> Turn:
        body = {"model": self.name, "messages": messages, "stream": True, "temperature": 0.2, "max_tokens": 2000, **settings.argus.extra}
        if tools:
            body["tools"] = tools
        out, calls = Turn(), {}
        async with self._http.stream("POST", "/chat/completions", json=body) as r:
            r.raise_for_status()
            async for line in r.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                part = json.loads(data)
                if part.get("error"):
                    raise ValueError("an error inside the stream")
                for choice in part.get("choices") or []:
                    delta = choice.get("delta") or {}
                    if delta.get("content"):
                        out.text += delta["content"]
                        written(out.text)
                    for c in delta.get("tool_calls") or []:
                        call = calls.setdefault(c.get("index", 0), {"id": "", "name": "", "arguments": ""})
                        call["id"] = c.get("id") or call["id"]
                        call["name"] += (c.get("function") or {}).get("name") or ""
                        call["arguments"] += (c.get("function") or {}).get("arguments") or ""
        out.calls = [{**c, "id": c["id"] or f"call_{i}"} for i, c in sorted(calls.items()) if c["name"]]
        return out
