"""A fake Anthropic client (client.messages.stream(**kw) -> context manager with
get_final_message()), as engine/tests/coach/test_writer.py uses. No network."""

from __future__ import annotations

import json
from copy import deepcopy
from types import SimpleNamespace

# Cites field ids only; check() passes it against any EngineResult.
CLEAN_DRAFT = {
    "headline": "Over this record your net is {core.net}.",
    "where_you_stand": ["core.net", "core.win_rate"],
    "findings": [],
    "playbook": [],
    "next_100": [],
    "not_sure_yet": [],
}
# A bare digit: check() fails it with bare_digit every time.
DIGIT_DRAFT = {**CLEAN_DRAFT, "headline": "You lost 412 dollars on trade 3; net {core.net}."}


def clean_for(request: dict) -> dict:
    """CLEAN_DRAFT plus what level new requires: every starter rule, citing its own
    ref, and the starter target first in next_100 (read from the request's llm_view);
    and any process rule the engine offers (exit_at_plan), citing its own ref."""
    view = json.loads(request["messages"][0]["content"][0]["text"])
    draft = json.loads(json.dumps(CLEAN_DRAFT))
    draft["playbook"] = [{"rule": s["rule"], "why": "A fixed starting rule while your record grows.",
                          "based_on": [s["ref"]]} for s in view["starter"]]
    draft["playbook"] += process_rules(view)
    if view["starter"]:
        draft["next_100"] = [{"target_id": t["ref"], "why": "Build the record first."}
                             for t in view["targets"]]
    return draft


def process_rules(view: dict) -> list[dict]:
    """A playbook entry for each process rule in the view (adherence, never priced)."""
    return [{"rule": p["rule"], "why": "Let your stop or your target close each trade, as you planned it.",
             "based_on": [p["ref"]]} for p in view.get("process", [])]


def reply(draft: dict | None, stop_reason: str = "end_turn"):
    content = [SimpleNamespace(type="thinking", thinking="", signature="sig")]
    if draft is not None:
        content.append(SimpleNamespace(type="text", text=json.dumps(draft)))
    return SimpleNamespace(stop_reason=stop_reason, content=content, stop_details=None)


class _Stream:
    def __init__(self, message):
        self._message = message

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_final_message(self):
        return self._message


class FakeClient:
    def __init__(self, replies):
        self.replies = list(replies)
        self.requests: list[dict] = []
        self.messages = self

    def stream(self, **kwargs):
        self.requests.append(deepcopy(kwargs))
        nxt = self.replies.pop(0)
        return _Stream(reply(nxt(kwargs)) if callable(nxt) else nxt)


class StubWriterClient:
    """Answers every call with clean_for(request): built from the request's llm_view
    only, never a network call. Never runs out, so one instance serves a poller (the
    web e2e suite's tests/e2e_poller.py). Passes the checker for a level-new record."""

    def __init__(self):
        self.requests: list[dict] = []
        self.messages = self

    def stream(self, **kwargs):
        self.requests.append(deepcopy(kwargs))
        return _Stream(reply(clean_for(kwargs)))
