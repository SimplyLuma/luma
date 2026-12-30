# SPDX-License-Identifier: Apache-2.0
"""Providers behind one interface: chat(messages, tools) -> a stream of events.

Events are dicts: {"type": "text", "text"}, {"type": "tool_call", "id",
"name", "arguments"}, {"type": "usage", "tokens_per_second"}, {"type": "cost",
"cost"} (dollars, when the service reports it), {"type": "error", "message"}. Tool calling is normalised here, not in the agent loop.
Phase 1 ships the OpenAI-compatible adapter, which covers llama-server,
Ollama, LM Studio and OpenRouter. OwnServer is the same protocol under
custom_endpoint's rules for a server the person added.
"""
from __future__ import annotations

import http.client
import json
import threading
import time
import urllib.error
import urllib.request
from typing import Iterator

from . import custom_endpoint

# What an HTTP status from a hosted service means for the person.
STATUS_MESSAGES = {
    401: "The model service didn't accept the key. Check it in Ari's Models settings.",
    402: "Your OpenRouter credit has run out, or this key reached its limit. Add credit or raise the key's "
         "limit on OpenRouter.",
    403: "The model service refused this request.",
    404: "That model isn't available any more. Choose another in Ari's Models settings.",
    408: "The model took too long to answer.",
    429: "The model is busy or you've reached its rate limit. Try again in a moment.",
}


# One answer is far smaller than this; anything larger is a broken or hostile server.
MAX_LINE = 1024 * 1024
MAX_REPLY = 16 * 1024 * 1024
MAX_SECONDS = 1800
MAX_CALLS = 32


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib repeats the Authorization header to wherever a redirect points."""

    def redirect_request(self, *_args, **_kwargs):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def _dicts(value) -> list[dict]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _str(value) -> str:
    return value if isinstance(value, str) else ""


class OpenAICompatible:
    status_messages = STATUS_MESSAGES

    def __init__(self, base_url: str, api_key: str, model: str, *, extra: dict | None = None,
                 headers: dict | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.extra = extra or {}
        self.headers = headers or {}
        # Optional metadata supplied by a model catalogue.  A missing value is
        # deliberately unknown; the server remains the authority in that case.
        self.context_window = 0
        self.max_output_tokens = 0

    @staticmethod
    def _message_tokens(message: dict) -> int:
        value = message.get("content", "")
        if not isinstance(value, str):
            value = json.dumps(value, ensure_ascii=False)
        return max(1, len(value) // 4)

    def _fit_context(self, messages: list[dict], output_tokens: int) -> list[dict]:
        if not self.context_window:
            return messages
        budget = max(1, self.context_window - output_tokens)
        total = sum(self._message_tokens(message) for message in messages)
        if total <= budget:
            return messages
        kept = list(messages)
        # Keep the system contract and the newest conversation turns.  This is
        # only used when the person supplied a context window; unknown windows
        # are never silently guessed.
        while len(kept) > 1 and total > budget:
            index = 1 if kept[0].get("role") == "system" else 0
            total -= self._message_tokens(kept.pop(index))
        return kept

    def _open(self, body: bytes):
        request = urllib.request.Request(
            self.base_url + "/chat/completions", data=body,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}", **self.headers})
        return _opener.open(request, timeout=300)

    def _status_message(self, code: int, _response) -> str:
        return self.status_messages.get(code, f"The model service answered with an error ({code}).")

    def _clean(self, message: str) -> str:
        """Services quote the key they refuse; it must not reach the screen, history or a log."""
        return message.replace(self.api_key, "(key)") if len(self.api_key) > 3 else message

    def chat(self, messages: list[dict], tools: list[dict] | None = None, *, max_tokens: int = 800,
             temperature: float = 0.4, stop: threading.Event | None = None) -> Iterator[dict]:
        if self.max_output_tokens:
            max_tokens = min(max_tokens, self.max_output_tokens)
        messages = self._fit_context(messages, max_tokens)
        body = {"model": self.model, "messages": messages, "stream": True,
                "max_tokens": max_tokens, "temperature": temperature, **self.extra}
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        started = time.monotonic()
        tokens = 0
        calls: dict[int, dict] = {}
        try:
            response = self._open(json.dumps(body).encode())
        except urllib.error.HTTPError as error:
            with error:
                yield {"type": "error", "message": self._status_message(error.code, error)}
            return
        except (OSError, http.client.HTTPException, ValueError) as error:
            yield {"type": "error", "message": self._clean(f"The model didn't answer: {error}")}
            return
        with response:
            received = 0
            while True:
                try:
                    raw = response.readline(MAX_LINE + 1)
                except (OSError, http.client.HTTPException, ValueError):
                    yield {"type": "error", "message": "The connection to the model was lost before it finished."}
                    return
                if not raw:
                    break
                if stop is not None and stop.is_set():
                    return
                received += len(raw)
                if len(raw) > MAX_LINE or received > MAX_REPLY or time.monotonic() - started > MAX_SECONDS:
                    yield {"type": "error", "message": "The model's answer was too long, so I stopped it."}
                    return
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(chunk, dict):
                    continue
                if chunk.get("error"):
                    problem = chunk["error"] if isinstance(chunk["error"], dict) else {"message": chunk["error"]}
                    code = problem.get("code")
                    yield {"type": "error", "message": self.status_messages.get(
                        code if isinstance(code, int) else 0,
                        "The model stopped with an error: " + self._clean(str(problem.get("message", "")))[:200])}
                    return
                usage = _dict(chunk.get("usage"))
                if isinstance(usage.get("cost"), (int, float)):
                    yield {"type": "cost", "cost": float(usage["cost"])}
                for choice in _dicts(chunk.get("choices")):
                    delta = _dict(choice.get("delta"))
                    for field in ("reasoning_content", "reasoning", "thinking"):
                        reasoning = delta.get(field)
                        if isinstance(reasoning, str) and reasoning:
                            yield {"type": "reasoning", "text": reasoning}
                    if _str(delta.get("content")):
                        tokens += 1
                        yield {"type": "text", "text": delta["content"]}
                    for call in _dicts(delta.get("tool_calls")):
                        index = call.get("index")
                        index = index if isinstance(index, int) else len(calls) if call.get("id") else max(calls, default=0)
                        if index not in calls and len(calls) == MAX_CALLS:
                            continue
                        slot = calls.setdefault(index, {"id": "", "name": "", "arguments": ""})
                        slot["id"] = _str(call.get("id")) or slot["id"]
                        function = _dict(call.get("function"))
                        slot["name"] += _str(function.get("name"))
                        arguments = function.get("arguments")
                        slot["arguments"] += json.dumps(arguments) if isinstance(arguments, dict) else _str(arguments)
                        tokens += 1
                timings = _dict(chunk.get("timings"))
                if isinstance(timings.get("predicted_per_second"), (int, float)):
                    yield {"type": "usage", "tokens_per_second": float(timings["predicted_per_second"])}
        for index in sorted(calls):
            call = calls[index]
            try:
                arguments = json.loads(call["arguments"] or "{}")
            except (ValueError, RecursionError):
                yield {"type": "error", "message": "The model produced a malformed tool call."}
                continue
            yield {"type": "tool_call", "id": call["id"] or f"call_{index}", "name": call["name"],
                   "arguments": arguments if isinstance(arguments, dict) else {}}
        elapsed = time.monotonic() - started
        if tokens and elapsed > 0:
            yield {"type": "usage", "tokens_per_second": tokens / elapsed, "estimated": True}


class OwnServer(OpenAICompatible):
    """The person's own server: every request goes through custom_endpoint's rules."""

    status_messages = custom_endpoint.STATUS_MESSAGES

    def __init__(self, base_url: str, api_key: str, model: str, *, allow_remote: bool, extra: dict | None = None) -> None:
        super().__init__(base_url, api_key, model, extra=extra)
        self.allow_remote = allow_remote

    def chat(self, *args, **kwargs) -> Iterator[dict]:
        try:
            yield from super().chat(*args, **kwargs)
        except custom_endpoint.EndpointError as error:
            yield {"type": "error", "message": str(error)}

    def _open(self, body: bytes):
        reply = custom_endpoint.send(self.base_url, "/chat/completions", self.api_key, body,
                                     allow_remote=self.allow_remote, timeout=custom_endpoint.CHAT_TIMEOUT)
        if reply.status == 200:
            return reply
        with reply:
            raise custom_endpoint.EndpointError(self._status_message(reply.status, reply))

    def _status_message(self, code: int, response) -> str:
        if code == 400:
            try:
                detail = response.body(65536, 5).decode("utf-8", "replace").lower()
            except (OSError, http.client.HTTPException, custom_endpoint.EndpointError):
                detail = ""
            if "tool" in detail:
                return "This model can't use Ari's tools. Choose another model on your server."
        return self.status_messages.get(code, f"Your server answered with an error ({code}).")
