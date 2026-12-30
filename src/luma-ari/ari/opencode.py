# SPDX-License-Identifier: Apache-2.0
"""Models through the person's OpenCode account.

An OpenCode account pays for models in two ways, and one key covers both: the
Go subscription, and credit for everything else. OpenCode invites other apps
to use either with a key from its Console, on terms this module keeps
(opencode.ai/docs/console/harnesses and /docs/console/go):

- the app names itself, and sends one session number per conversation;
- the free models are for the OpenCode program alone. Others are refused, so
  they are not listed;
- the account is the person's: they make the key, and it stays in the keyring.

The sign-in of an installed `opencode` is not read. It belongs to that program,
and its renewal token works once, so using it here would sign the person out
there.

The model list with the key is the check of the key. It costs nothing and says
what the person's workspace allows, so nothing here names a model but the
suggestion of a first one.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Iterator

from . import __version__, paths
from .cloud import CloudModel, cost_label
from .custom_endpoint import token_limit
from .providers import OpenAICompatible, _opener

LIST = "https://opencode.ai/console/api/v1/models"
# Every text model answers in this shape, whichever its maker's own is: OpenCode translates.
PLANS = {"go": "https://opencode.ai/inference/go/openai/v1", "credit": "https://opencode.ai/inference/openai/v1"}
PROVIDERS = {"opencode-go": "go", "opencode": "credit"}
KEYS_PAGE = "https://opencode.ai/console"
KEY_START = "oc_sk_"
OTHER_KEYS = {"sk-or-": "OpenRouter", "sk-ant-": "Anthropic", "sk-proj-": "OpenAI", "AIza": "Google"}
USER_AGENT = f"Luma-Ari/{__version__}"
LIST_MAX_AGE = 6 * 3600
MAX_LIST_BYTES = 8 * 1024 * 1024
MAX_MODELS = 300

STATUS_MESSAGES = {
    401: "OpenCode doesn't accept your key any more. Connect OpenCode again in Ari's Models.",
    402: "Your OpenCode credit has run out. Add credit in your OpenCode account, or choose another model.",
    403: "OpenCode doesn't allow this model with your key. It may be turned off in your OpenCode account, "
         "or your Go plan may have ended. Choose another model in Ari's Models.",
    404: "OpenCode doesn't have this model any more. Choose another in Ari's Models.",
    408: "The model took too long to answer.",
    410: "OpenCode doesn't have this model any more. Choose another in Ari's Models.",
    413: "This is more than the model can take at once. Start a new chat, or choose another model.",
    429: "The model is busy. Try again in a moment.",
}


class OpenCodeError(RuntimeError):
    pass


class KeyRefused(OpenCodeError):
    pass


# ── The key ────────────────────────────────────────────────────────────────

def _secret():
    import gi
    gi.require_version("Secret", "1")
    from gi.repository import Secret
    schema = Secret.Schema.new("org.projectluma.Ari.OpenCode", Secret.SchemaFlags.NONE,
                               {"service": Secret.SchemaAttributeType.STRING})
    return Secret, schema


def load_key() -> str:
    try:
        Secret, schema = _secret()
        return Secret.password_lookup_sync(schema, {"service": "opencode"}, None) or ""
    except Exception:  # no keyring, or it is locked
        return ""


def store_key(key: str) -> None:
    try:
        Secret, schema = _secret()
        stored = Secret.password_store_sync(schema, {"service": "opencode"}, Secret.COLLECTION_DEFAULT,
                                            "OpenCode key for Ari", key, None)
    except Exception:
        stored = False
    if not stored:
        raise OpenCodeError("The keyring didn't accept the key.")


def forget_key() -> bool:
    """False when the keyring couldn't be asked."""
    try:
        Secret, schema = _secret()
        Secret.password_clear_sync(schema, {"service": "opencode"}, None)
        return True
    except Exception:
        return False


def check_key(key: str) -> str:
    """The key as pasted, or why it can't be one. Older keys start with sk-; OpenCode decides about those."""
    key = key.strip()
    other = next((name for start, name in OTHER_KEYS.items() if key.startswith(start)), None)
    if other:
        raise OpenCodeError(f"That's a key for {other}. OpenCode's start with {KEY_START}.")
    if not key.startswith((KEY_START, "sk-")):
        raise OpenCodeError(f"That doesn't look like an OpenCode key. They start with {KEY_START}.")
    if not re.fullmatch(r"[\x21-\x7e]{12,512}", key):
        raise OpenCodeError("That key isn't complete. Copy it again from OpenCode.")
    return key


# ── The person's models ────────────────────────────────────────────────────

def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _text(value, limit: int = 200) -> str:
    return value.strip()[:limit] if isinstance(value, str) and value.isprintable() else ""


def _price(value) -> float | None:
    """Dollars per million tokens; prices that depend on the hour start at the usual one."""
    value = _dict(value).get("price")
    return float(value) if type(value) in (int, float) and 0 <= value < 1e6 else None


def fetch(key: str) -> dict:
    """The person's models, and the check of the key."""
    request = urllib.request.Request(LIST, headers={"Authorization": f"Bearer {key}", "Accept": "application/json",
                                                    "User-Agent": USER_AGENT})
    try:
        with _opener.open(request, timeout=20) as response:
            data = response.read(MAX_LIST_BYTES + 1)
        if len(data) > MAX_LIST_BYTES:
            raise ValueError
        value = json.loads(data)
        if not isinstance(value, dict):
            raise ValueError
        return value
    except urllib.error.HTTPError as error:
        with error:
            if error.code == 401:
                raise KeyRefused("OpenCode doesn't know that key. It may have expired. Make a new one and paste it here.") from None
            if error.code == 403:
                raise KeyRefused("That key may not use models. Make a new one in OpenCode and leave its permissions as they are.") from None
            if error.code == 429:
                raise OpenCodeError("OpenCode is busy. Try again in a moment.") from None
            raise OpenCodeError("OpenCode has a problem right now. Try again in a moment.") from None
    except (ValueError, RecursionError):
        raise OpenCodeError("OpenCode answered with something Ari doesn't understand.") from None
    except (OSError, http.client.HTTPException):
        raise OpenCodeError("OpenCode couldn't be reached. Check the connection.") from None


def parse(value: dict) -> list[dict]:
    """The models that chat and use tools; those of the Go plan first, and only once.

    A model without a price is for OpenCode itself, or is paid for with the
    person's conversations as training data. Neither is offered.
    """
    found: dict[str, dict] = {}
    for provider, plan in PROVIDERS.items():
        for identity, row in _dict(_dict(value.get(provider)).get("models")).items():
            row = _dict(row)
            name, capabilities, modalities = _text(row.get("name")), _dict(row.get("capabilities")), _dict(row.get("modalities"))
            cost = _dict(_dict(row.get("cost")).get("text"))
            prompt, completion = _price(cost.get("input")), _price(cost.get("output"))
            if (identity in found or not re.fullmatch(r"[\w.:/-]{1,200}", identity, re.ASCII) or not name
                    or row.get("type", "chat") != "chat"
                    or not _dict(capabilities.get("tools")).get("supported")
                    or "text" not in (modalities.get("input") or ["text"]) or "text" not in (modalities.get("output") or ["text"])
                    or prompt is None or completion is None or not prompt + completion):
                continue
            limit = _dict(row.get("limit"))
            chat = _dict(_dict(row.get("api")).get("chat-completions"))
            found[identity] = {
                "id": f"{plan}/{identity}", "name": name, "released": _text(row.get("release_date")),
                "knowledge": _text(row.get("knowledge")), "prompt": prompt, "completion": completion,
                "context_window": token_limit(limit.get("input")) or token_limit(limit.get("context")),
                "max_output_tokens": token_limit(limit.get("output")),
                "temperature": capabilities.get("temperature") is True,
                "reasoning_field": _text(_dict(chat.get("compatibility")).get("reasoning_field"), 40)}
    # There can be a hundred: the newest are the ones to see.
    rows = sorted(found.values(), key=lambda row: row["released"], reverse=True)
    rows.sort(key=lambda row: row["id"].split("/", 1)[0] != "go")
    return rows[:MAX_MODELS]


def workspace(value: dict) -> str:
    """"Acme Inc. / OpenCode" -> "Acme Inc.": which of the person's workspaces the key belongs to."""
    name = next((_text(_dict(value.get(provider)).get("name")) for provider in PROVIDERS if value.get(provider)), "")
    return name.rsplit(" / ", 1)[0] if " / " in name else ""


def priced(row: dict) -> CloudModel:
    return CloudModel(row["id"], row["name"], row["context_window"], row["prompt"] / 1e6, row["completion"] / 1e6,
                      row["knowledge"])


def describe(row: dict) -> dict:
    """What the app shows about a model."""
    if row["id"].startswith("go/"):
        return {"id": row["id"], "name": row["name"], "note": "In your Go plan", "expensive": False}
    model = priced(row)
    return {"id": row["id"], "name": row["name"], "note": cost_label(model), "expensive": model.cost_class == "high"}


def suggestion(rows: list[dict], path: Path | None = None) -> str:
    """A first model: quick, good with tools and cheap. The first suggested one the person has, else their cheapest."""
    try:
        wanted = json.loads((path or paths.share_dir() / "cloud-models.json").read_text())["opencode"]["first"]
    except (OSError, ValueError, KeyError, TypeError):
        wanted = []
    have = {row["id"].split("/", 1)[1]: row["id"] for row in rows}
    plan = [row for row in rows if row["id"].startswith("go/")] or rows
    return next((have[identity] for identity in wanted if identity in have),
                min(plan, key=lambda row: priced(row).typical_cost)["id"] if plan else "")


# ── Answers ────────────────────────────────────────────────────────────────

def _until(seconds: str | None) -> str:
    try:
        minutes = int(float(seconds or "")) // 60 + 1
    except (ValueError, OverflowError):
        return ""
    if minutes < 2:
        return ""
    if minutes < 90:
        return f" It opens again in about {minutes} minutes."
    hours = round(minutes / 60)
    return f" It opens again in about {hours} hours." if hours < 36 else f" It opens again in about {round(hours / 24)} days."


class OpenCode(OpenAICompatible):
    status_messages = STATUS_MESSAGES

    def __init__(self, key: str, row: dict, on_cost=None, on_refused=None) -> None:
        self.plan, identity = row["id"].split("/", 1)
        super().__init__(PLANS[self.plan], key, identity, extra={"stream_options": {"include_usage": True}},
                         headers={"User-Agent": USER_AGENT})
        self.context_window, self.max_output_tokens = row["context_window"], row["max_output_tokens"]
        self.temperature = row["temperature"]
        self.reasoning_field = row["reasoning_field"]
        self.on_cost, self.on_refused = on_cost, on_refused
        self._thoughts: dict[str, str] = {}

    def use_conversation(self, conversation: str) -> None:
        """One number per conversation, which OpenCode asks for. It says nothing about the chat it stands for."""
        self.headers["x-opencode-session"] = "ses_" + hashlib.sha256(("ari:" + conversation).encode()).hexdigest()[:32]

    def _with_thoughts(self, messages: list[dict]) -> list[dict]:
        """Some models refuse the result of a tool without the thought that led to it."""
        if not self.reasoning_field:
            return messages
        return [{**message, self.reasoning_field: self._thoughts.get(message["tool_calls"][0]["id"], "")}
                if message.get("tool_calls") else message for message in messages]

    def chat(self, messages, tools=None, **kwargs) -> Iterator[dict]:
        thought, first_call = [], True
        for event in super().chat(self._with_thoughts(messages), tools, **kwargs):
            if event["type"] == "cost":  # OpenCode's own account, not the ledger of another service
                if self.on_cost is not None:
                    self.on_cost(event["cost"])
                continue
            if event["type"] == "reasoning":
                thought.append(event["text"])
            elif event["type"] == "tool_call" and first_call:
                self._thoughts[event["id"]], first_call = "".join(thought), False
            yield event

    def _status_message(self, code: int, response) -> str:
        try:
            detail = response.read(65536).decode("utf-8", "replace")
        except (OSError, http.client.HTTPException, ValueError):
            detail = ""
        return self._say(code, detail, getattr(response, "headers", None))

    def _unreachable(self, error: Exception) -> str:
        return ("The model took too long to answer." if isinstance(error, TimeoutError) else
                "OpenCode couldn't be reached. Check the connection.")

    def _stream_message(self, problem: dict) -> str:
        code = problem.get("code")
        return self._say(code if isinstance(code, int) else 0, json.dumps(problem), None)

    def _say(self, code: int, detail: str, headers) -> str:
        retry = headers.get("Retry-After") if headers is not None else None
        detail = detail.lower()
        if "budget" in detail and code in (402, 403, 429):
            return "You've reached the spending limit set in your OpenCode account. Raise it there, or choose another model."
        if self.plan == "go" and (code == 402 or "usagelimit" in detail or "usage limit" in detail or code == 429 and _until(retry)):
            return ("You've reached the limit of your OpenCode Go plan." + _until(retry)
                    + " Until then, choose a model that isn't in the plan, or one on this computer.")
        if "credit" in detail or "insufficient" in detail and "balance" in detail:
            return STATUS_MESSAGES[402]
        if code == 401 and self.on_refused is not None:
            self.on_refused()
        if code == 400 and re.search(r"context.{0,12}(length|size|window)", detail):
            return STATUS_MESSAGES[413]
        if "overloaded" in detail or "rate limit" in detail or "rate_limit" in detail:
            return STATUS_MESSAGES[429]
        if code >= 500 or not code:
            return "OpenCode has a problem with this model right now. Try again in a moment, or choose another model."
        return STATUS_MESSAGES.get(code, f"OpenCode answered with an error ({code}).")
