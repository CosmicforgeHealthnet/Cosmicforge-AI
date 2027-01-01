"""Adapter for any OpenAI-compatible chat-completions API.

Groq, OpenRouter, llama.cpp's server and vLLM all speak this format, so one small
adapter covers every route used today. Only identifiers and status codes are ever
logged or raised, never prompt or reply text.
"""

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from cosmicforge_ai.models.gateway import (
    Completion,
    EmbeddingKind,
    Message,
    ModelError,
    StreamChunk,
    TextDelta,
    ToolCall,
    ToolSpec,
)


class OpenAICompatibleModel:
    def __init__(
        self,
        *,
        name: str,
        base_url: str,
        model: str,
        http: httpx.AsyncClient,
        api_key: str | None = None,
        timeout_seconds: float = 30.0,
        max_tokens: int = 2048,
    ) -> None:
        self.name = name
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._models_url = base_url.rstrip("/") + "/models"
        self._model = model
        self.model = model  # the model id, for kill switches and usage records
        self._http = http
        self._api_key = api_key
        self._timeout = timeout_seconds
        self._max_tokens = max_tokens

    async def complete(self, messages: list[Message], tools: list[ToolSpec]) -> Completion:
        body: dict[str, Any] = {
            "model": self._model,
            "messages": [_wire_message(m) for m in messages],
            "max_tokens": self._max_tokens,
        }
        if tools:
            body["tools"] = [_wire_tool(t) for t in tools]
            body["tool_choice"] = "auto"
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}

        try:
            response = await self._http.post(
                self._url, json=body, headers=headers, timeout=self._timeout
            )
        except httpx.TimeoutException as exc:
            raise ModelError(self.name, "timeout") from exc
        except httpx.HTTPError as exc:
            raise ModelError(self.name, f"transport error ({type(exc).__name__})") from exc

        if response.status_code != 200:
            raise ModelError(self.name, f"HTTP {response.status_code}")
        try:
            return self._parse(response.json())
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ModelError(self.name, "malformed response") from exc

    async def probe(self) -> None:
        """A free health check (``GET /models``, no tokens): the provider answers and
        accepts the key. Raises ``ModelError`` otherwise."""
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        try:
            response = await self._http.get(
                self._models_url, headers=headers, timeout=min(self._timeout, 10.0)
            )
        except httpx.TimeoutException as exc:
            raise ModelError(self.name, "timeout") from exc
        except httpx.HTTPError as exc:
            raise ModelError(self.name, f"transport error ({type(exc).__name__})") from exc
        if response.status_code != 200:
            raise ModelError(self.name, f"HTTP {response.status_code}")

    async def stream(
        self, messages: list[Message], tools: list[ToolSpec]
    ) -> AsyncIterator[StreamChunk]:
        """The reply piece by piece (``"stream": true``), then the whole ``Completion``.
        Tool calls arrive in fragments and are put back together before they are returned."""
        body: dict[str, Any] = {
            "model": self._model,
            "messages": [_wire_message(m) for m in messages],
            "max_tokens": self._max_tokens,
            "stream": True,
            # Token counts in the last chunk (Groq, OpenAI-compatible servers, llama.cpp).
            "stream_options": {"include_usage": True},
        }
        if tools:
            body["tools"] = [_wire_tool(t) for t in tools]
            body["tool_choice"] = "auto"
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        text: list[str] = []
        calls: dict[int, dict[str, str]] = {}
        usage: dict[str, int] = {}
        model = self._model
        try:
            async with self._http.stream(
                "POST", self._url, json=body, headers=headers, timeout=self._timeout
            ) as response:
                if response.status_code != 200:
                    raise ModelError(self.name, f"HTTP {response.status_code}")
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    try:
                        chunk = json.loads(payload)
                    except ValueError as exc:
                        raise ModelError(self.name, "malformed stream") from exc
                    model = str(chunk.get("model") or model)
                    reported = chunk.get("usage") or (chunk.get("x_groq") or {}).get("usage")
                    if isinstance(reported, dict):
                        usage = {k: v for k, v in reported.items() if isinstance(v, int)}
                    for choice in chunk.get("choices") or []:
                        delta = choice.get("delta") or {}
                        if piece := delta.get("content"):
                            text.append(piece)
                            yield TextDelta(piece)
                        for fragment in delta.get("tool_calls") or []:
                            call = calls.setdefault(
                                int(fragment.get("index", 0)), {"id": "", "name": "", "args": ""}
                            )
                            call["id"] = fragment.get("id") or call["id"]
                            function = fragment.get("function") or {}
                            call["name"] += function.get("name") or ""
                            call["args"] += function.get("arguments") or ""
        except httpx.TimeoutException as exc:
            raise ModelError(self.name, "timeout") from exc
        except httpx.HTTPError as exc:
            raise ModelError(self.name, f"transport error ({type(exc).__name__})") from exc
        tool_calls = tuple(
            ToolCall(id=c["id"] or f"call-{i}", name=c["name"], arguments=c["args"] or "{}")
            for i, c in sorted(calls.items())
            if c["name"]
        )
        yield Completion(
            message=Message(role="assistant", content="".join(text) or None, tool_calls=tool_calls),
            route=self.name,
            model=model,
            usage=usage,
        )

    def _parse(self, data: dict[str, Any]) -> Completion:
        message = data["choices"][0]["message"]
        calls = tuple(
            ToolCall(
                id=str(call["id"]),
                name=str(call["function"]["name"]),
                arguments=_arguments(call["function"].get("arguments")),
            )
            for call in message.get("tool_calls") or []
        )
        usage = data.get("usage") or {}
        return Completion(
            message=Message(role="assistant", content=message.get("content"), tool_calls=calls),
            route=self.name,
            model=str(data.get("model") or self._model),
            usage={k: v for k, v in usage.items() if isinstance(v, int)},
        )


class OpenAICompatibleEmbedder:
    """``POST /embeddings`` on any OpenAI-compatible server (llama.cpp, vLLM, ...)."""

    def __init__(
        self,
        *,
        name: str,
        base_url: str,
        model: str,
        http: httpx.AsyncClient,
        api_key: str | None = None,
        timeout_seconds: float = 30.0,
        query_prefix: str = "",
        passage_prefix: str = "",
    ) -> None:
        self.name = name
        self.model = model
        self._url = base_url.rstrip("/") + "/embeddings"
        self._http = http
        self._api_key = api_key
        self._timeout = timeout_seconds
        self._prefix = {"query": query_prefix, "passage": passage_prefix}

    async def embed(self, texts: list[str], kind: EmbeddingKind) -> list[list[float]]:
        if not texts:
            return []
        body = {"model": self.model, "input": [self._prefix[kind] + t for t in texts]}
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        try:
            response = await self._http.post(
                self._url, json=body, headers=headers, timeout=self._timeout
            )
        except httpx.TimeoutException as exc:
            raise ModelError(self.name, "timeout") from exc
        except httpx.HTTPError as exc:
            raise ModelError(self.name, f"transport error ({type(exc).__name__})") from exc
        if response.status_code != 200:
            raise ModelError(self.name, f"HTTP {response.status_code}")
        try:
            rows = sorted(response.json()["data"], key=lambda row: row["index"])
            vectors = [[float(x) for x in row["embedding"]] for row in rows]
        except (ValueError, KeyError, TypeError) as exc:
            raise ModelError(self.name, "malformed response") from exc
        if len(vectors) != len(texts):
            raise ModelError(self.name, "malformed response")
        return vectors


def _arguments(raw: Any) -> str:
    if raw is None or raw == "":
        return "{}"
    return raw if isinstance(raw, str) else json.dumps(raw)


def _wire_tool(tool: ToolSpec) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description,
            "parameters": tool.parameters,
        },
    }


def _wire_message(message: Message) -> dict[str, Any]:
    wire: dict[str, Any] = {"role": message.role, "content": message.content}
    if message.tool_calls:
        wire["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": call.arguments},
            }
            for call in message.tool_calls
        ]
    if message.tool_call_id is not None:
        wire["tool_call_id"] = message.tool_call_id
    return wire
