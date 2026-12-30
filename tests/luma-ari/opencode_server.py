# SPDX-License-Identifier: Apache-2.0
"""A server on this computer that behaves like OpenCode's: its model list, answers and errors. Made-up keys only."""
import json

from own_server import OwnServer, stream

KEY = "oc_sk_000000000000_madeUpForTests_1234567890"


def model(name, prompt, completion, *, released="2026-10-07", tools=True, kind="chat", temperature=True, output=("text",),
          thought="", context=1000000):
    api = {"chat-completions": {"base_url": "https://elsewhere.example/v1",  # never followed
                                "compatibility": {"reasoning_field": thought} if thought else {}}}
    return {"type": kind, "name": name, "release_date": released, "knowledge": "2026-06",
            "modalities": {"input": ["text", "image/png"], "output": list(output)},
            "capabilities": {"tools": {"supported": tools}, "temperature": temperature},
            "limit": {"context": context, "output": 65536},
            "cost": {"text": {"input": {"price": prompt}, "output": {"price": completion}}},
            "api": api}


GO = {"kimi-k3": model("Kimi K3", 3, 15, released="2026-07-16", temperature=False, thought="reasoning_content"),
      "claude-haiku-5-5": model("Claude Haiku 5.5", .1, .5, temperature=False),
      "glm-5.3": model("GLM-5.3", 1.4, 4.4, released="2026-08-14"),
      "beam-contributor": model("Beam Contributor", 0, 0),
      "jev-1.16": model("Jev 1.16", .021, 0, kind="decision")}
CREDIT = {"claude-haiku-5-5": model("Claude Haiku 5.5", .1, .5, temperature=False),
          "claude-opus-5-6": model("Claude Opus 5.6", 5, 25, released="2026-12-01", temperature=False),
          "gpt-6.1-sol": model("GPT-6.1 Sol", 2, 10, released="2026-11-02", temperature=False),
          "gpt-5": model("GPT-5", 1.07, 8.5, released="2025-08-07", temperature=False),
          "big-pickle": model("Big Pickle", 0, 0, released="2025-10-17"),
          "no-tools": model("No Tools", 1, 1, tools=False),
          "text-embedding-3-small": model("text-embedding-3-small", .02, 0, kind="embedding")}


def listing(*, go=True, credit=True, more=0):
    extra = {f"some-model-{index}": model(f"Some Model {index}", .5, 2, released=f"2026-0{1 + index % 9}-01") for index in range(more)}
    value = {"opencode": {"id": "opencode", "name": "Example Workshop / OpenCode", "models": {**CREDIT, **extra} if credit else {}},
             "console-openai": {"id": "console-openai", "name": "Example Workshop / OpenAI", "models": {"own": model("Own", 1, 1)}}}
    if go:
        value["opencode-go"] = {"id": "opencode-go", "name": "Example Workshop / OpenCode Go", "models": GO}
    return value


def refusal(status, kind, message, **headers):
    return status, {name.replace("_", "-"): value for name, value in headers.items()}, json.dumps(
        {"error": {"type": kind, "message": message}}).encode()


def answer(*deltas, cost=0.0, source="balance"):
    usage = {"choices": [], "usage": {"prompt_tokens": 12, "completion_tokens": 3, "cost": cost, "opencode": {"billing_source": source}}}
    return 200, {}, stream(*deltas).replace(b"data: [DONE]", b"data: " + json.dumps(usage).encode() + b"\n\ndata: [DONE]")


class OpenCodeServer(OwnServer):
    def __init__(self, *, chat=None, **kinds):
        super().__init__(key=KEY, chat=chat or (lambda _request: answer({"content": "Hel"}, {"content": "lo"}, cost=.002)),
                         models=lambda _request: (200, {}, json.dumps(self.value).encode()))
        self.value = listing(**kinds)

    def addresses(self):
        """What ari.opencode is given instead of opencode.ai."""
        return {"LIST": self.url + "/console/api/v1/models",
                "PLANS": {"go": self.url + "/inference/go/openai/v1", "credit": self.url + "/inference/openai/v1"}}
