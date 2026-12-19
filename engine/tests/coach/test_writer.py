"""Writer (§9.3, §9.4): ask Claude for a DraftReport, check it, retry, never return it unchecked.

Every test uses a fake client that records each request and returns canned replies:
no network, no API key, and the anthropic SDK is never imported on this path.
"""

import json
import logging
import unicodedata
from copy import deepcopy
from types import SimpleNamespace

import pytest

from coach_engine.coach.checker import check
from coach_engine.coach.resolve import (
    ResolvedFinding,
    ResolvedReport,
    ResolvedRule,
    ResolvedStat,
    ResolvedTarget,
    resolve,
)
from coach_engine.coach.schema import DraftReport, draft_report_json_schema
from coach_engine.coach.writer import (
    DEFAULT_MODEL,
    HeldReport,
    TraderContext,
    system_prompt,
    write_report,
)
from coach_engine.ids import starter_ref
from coach_engine.result import EngineResult, PrivacyError, StarterRuleOut, analyze
from coach_engine.simulate import CapPerDay
from test_checker import _clean  # the Task 16 clean draft
from test_result import infos, make_fills, pattern_days  # the Task 12 fixture

# Synthetic, distinctive account names: neither may ever reach a request.
ACCT = "QUOKKA-LEDGER-73104"
COPY = "WOMBAT-LEDGER-58269"


@pytest.fixture(scope="module")
def result() -> EngineResult:
    return analyze(make_fills(pattern_days(), accounts=(ACCT, COPY)), infos(ACCT, COPY))


def _clean_json() -> str:
    return json.dumps(_clean())


def _digit_json() -> str:
    d = _clean()
    d["headline"] = "Your 3rd trade and later cost you 412 dollars; overall your net is {core.net}."
    return json.dumps(d)


def _reply(text: str | None, stop_reason: str = "end_turn"):
    content = [SimpleNamespace(type="thinking", thinking="", signature="sig")]
    if text is not None:
        content.append(SimpleNamespace(type="text", text=text))
    return SimpleNamespace(stop_reason=stop_reason, content=content,
                           stop_details=SimpleNamespace(category="general_harms", explanation=None)
                           if stop_reason == "refusal" else None)


class _FakeStream:
    """What `with client.messages.stream(...) as stream` yields: get_final_message() only."""

    def __init__(self, message):
        self._message = message
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True
        return False

    def get_final_message(self):
        assert not self.closed, "get_final_message() called outside the stream's context"
        return self._message


class FakeClient:
    """Stands in for anthropic.Anthropic(): client.messages.stream(**kw) records kw.

    create() fails the test: the writer must take the streaming path.
    """

    def __init__(self, replies):
        self.replies = list(replies)
        self.requests: list[dict] = []
        self.streams: list[_FakeStream] = []
        self.messages = self

    def stream(self, **kwargs):
        self.requests.append(deepcopy(kwargs))
        s = _FakeStream(self.replies.pop(0))
        self.streams.append(s)
        return s

    def create(self, **kwargs):
        raise AssertionError("non-streaming messages.create() used; the writer must stream")


@pytest.fixture(autouse=True)
def _no_model_env(monkeypatch):
    monkeypatch.delenv("COACH_MODEL", raising=False)


def test_fixture_drafts(result):
    # guard the canned replies: the clean one passes, the digit one fails on bare_digit only
    assert check(DraftReport.model_validate_json(_clean_json()), result) == []
    vs = check(DraftReport.model_validate_json(_digit_json()), result)
    assert vs and {v.code for v in vs} == {"bare_digit"}


# --- the brief's tests -------------------------------------------------------

def test_retry_then_pass(result):
    client = FakeClient([_reply(_digit_json()), _reply(_clean_json())])
    out = write_report(result, None, None, client=client)
    assert len(client.requests) == 2
    assert isinstance(out, ResolvedReport)
    assert out == resolve(DraftReport.model_validate_json(_clean_json()), result)
    # the retry carries the previous output and every violation (code, path, detail)
    second = client.requests[1]["messages"]
    assert [m["role"] for m in second] == ["user", "assistant", "user"]
    assert [b.text for b in second[1]["content"] if b.type == "text"] == [_digit_json()]
    feedback = second[2]["content"]
    for v in check(DraftReport.model_validate_json(_digit_json()), result):
        assert v.code in feedback and v.path in feedback and v.detail in feedback
    assert "full" in feedback.lower()
    # the first turn is unchanged, so the cached prefix holds
    assert second[0] == client.requests[0]["messages"][0]


def test_held_after_three_failures(result, caplog):
    client = FakeClient([_reply(_digit_json())] * 3)
    with caplog.at_level(logging.INFO, logger="coach_engine.coach.writer"):
        out = write_report(result, None, None, client=client)
    assert len(client.requests) == 3
    assert isinstance(out, HeldReport)
    assert len(out.attempts) == 3
    assert [a.outcome for a in out.attempts] == ["violations"] * 3
    assert out.violations and {v.code for v in out.violations} == {"bare_digit"}
    assert out.violations == out.attempts[-1].violations
    # logged: counts and codes only, never the draft text or trader data
    held = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert held and "held" in held[-1].getMessage() and "bare_digit" in held[-1].getMessage()
    logs = caplog.text
    assert "412" not in logs and "dollars" not in logs and ACCT not in logs and "core.net" not in logs


def test_payload_has_no_raw_fills(result):
    client = FakeClient([_reply(_clean_json())])
    write_report(result, None, None, client=client)
    sent = json.dumps(client.requests, default=str)
    assert result.fill_ids and not any(fid in sent for fid in result.fill_ids)
    for seg in result.segments:
        assert not any(did in sent for did in seg.decision_ids)
    # the engine data sent is exactly llm_view(), nothing else from the result
    user = client.requests[0]["messages"][0]["content"]
    assert user[0]["text"] == json.dumps(result.llm_view(), sort_keys=True)


# --- controller extras -------------------------------------------------------

def test_payload_has_no_account_names(result):
    client = FakeClient([_reply(_digit_json()), _reply(_clean_json())])
    write_report(result, TraderContext(stated_rules=["No trades after lunch"]), None, client=client)
    sent = json.dumps(client.requests, default=str)
    for name in (ACCT, COPY, "QUOKKA", "WOMBAT"):
        assert name not in sent
    assert "ACC1" in sent  # aliases do go


def test_context_naming_an_account_is_refused(result):
    client = FakeClient([])
    ctx = TraderContext(stated_rules=[f"On {ACCT} I only trade the open"])
    with pytest.raises(PrivacyError):
        write_report(result, ctx, None, client=client)
    assert client.requests == []


def test_request_uses_structured_outputs_not_a_forced_tool(result):
    client = FakeClient([_reply(_clean_json())])
    write_report(result, None, None, client=client)
    req = client.requests[0]
    assert "tool_choice" not in req and "tools" not in req
    assert req["output_config"] == {"effort": "high",
                                    "format": {"type": "json_schema", "schema": draft_report_json_schema()}}
    assert req["thinking"] == {"type": "adaptive"}
    assert req["max_tokens"] >= 64000  # thinking counts toward it at effort high
    assert "stream" not in req  # messages.stream() sets it itself
    # streamed through the context-manager helper, which was closed after the final message
    assert len(client.streams) == 1 and client.streams[0].closed
    # stable system prompt first, marked for prompt caching
    assert req["system"] == [{"type": "text", "text": system_prompt(),
                              "cache_control": {"type": "ephemeral"}}]
    # the engine block (stable across retries) ends the cached prefix
    assert req["messages"][0]["content"][-1].get("cache_control") == {"type": "ephemeral"}


def test_model_defaults_and_env_override(result, monkeypatch):
    client = FakeClient([_reply(_clean_json())] * 3)
    write_report(result, None, None, client=client)
    assert client.requests[-1]["model"] == DEFAULT_MODEL == "claude-opus-5-5"
    monkeypatch.setenv("COACH_MODEL", "claude-sonnet-5-5")
    write_report(result, None, None, client=client)
    assert client.requests[-1]["model"] == "claude-sonnet-5-5"
    write_report(result, None, None, client=client, model="claude-fable-5-2")
    assert client.requests[-1]["model"] == "claude-fable-5-2"


@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens"])
def test_refusal_and_max_tokens_count_as_failed_attempts(result, stop_reason):
    client = FakeClient([_reply(None if stop_reason == "refusal" else _clean_json()[:200], stop_reason),
                         _reply(_clean_json())])
    out = write_report(result, None, None, client=client)
    assert isinstance(out, ResolvedReport)
    assert len(client.requests) == 2
    # nothing from the failed reply is replayed: the retry is the original request
    assert client.requests[1]["messages"] == client.requests[0]["messages"]

    held = write_report(result, None, None, client=FakeClient([_reply(None, stop_reason)] * 3))
    assert isinstance(held, HeldReport)
    assert [a.outcome for a in held.attempts] == [stop_reason] * 3
    assert held.violations == []


def test_refusal_even_with_text_is_never_used(result):
    # a refused reply may carry partial text; it is discarded, not parsed
    client = FakeClient([_reply(_clean_json(), "refusal")] * 3)
    out = write_report(result, None, None, client=client)
    assert isinstance(out, HeldReport)


def test_schema_parse_failure_retries_with_errors(result):
    bad = _clean()
    bad["findings"][0]["finding_id"] = "finding.one"
    client = FakeClient([_reply("not json at all"), _reply(json.dumps(bad)), _reply(_clean_json())])
    out = write_report(result, None, None, client=client)
    assert isinstance(out, ResolvedReport)
    assert len(client.requests) == 3
    feedback = client.requests[2]["messages"][-1]["content"]
    assert "findings.0.finding_id" in feedback
    assistant = client.requests[2]["messages"][-2]
    assert assistant["role"] == "assistant"
    assert [b.text for b in assistant["content"] if b.type == "text"] == [json.dumps(bad)]


def test_max_retries_bounds_calls(result):
    client = FakeClient([_reply(_digit_json())] * 5)
    out = write_report(result, None, None, client=client, max_retries=0)
    assert isinstance(out, HeldReport) and len(client.requests) == 1
    with pytest.raises(ValueError):
        write_report(result, None, None, client=client, max_retries=-1)


def test_context_and_previous_report_are_sent_after_the_engine_block(result):
    previous = resolve(DraftReport.model_validate_json(_clean_json()), result)
    ctx = TraderContext(stated_rules=["Only the first hour"], goals=["Follow my cap every day"])
    client = FakeClient([_reply(_clean_json())])
    write_report(result, ctx, previous, client=client)
    blocks = client.requests[0]["messages"][0]["content"]
    text = "\n".join(b["text"] for b in blocks)
    assert "Only the first hour" in text and "Follow my cap every day" in text
    assert previous.headline in text
    assert blocks[0]["text"] == json.dumps(result.llm_view(), sort_keys=True)


def test_system_prompt_states_the_rules():
    s = system_prompt()
    for must in ["{", "find.", ".impact", "sim", "registry", "Not investment advice",
                 "strong", "worth_testing", "too_early"]:
        assert must in s, must
    low = s.lower()
    assert "digit" in low and "market" in low and "stop-size" in low
    assert "why, from your record" in low  # the voice examples are part of it


def _with_starter(res: EngineResult) -> EngineResult:
    """res with a starter rule, as a level-new result lists (for the starter example)."""
    rule = CapPerDay(n=2)
    return res.model_copy(update={"starter": [StarterRuleOut(ref=starter_ref(rule), rule=rule)]})


def test_voice_examples_pass_the_language_checks(result):
    # The examples are written in refs; whatever the refs, no digit, banned rule or market call.
    from coach_engine.coach.writer import voice_examples
    lines = voice_examples()
    assert len(lines) == 7
    for line in lines:
        d = _clean()
        d["not_sure_yet"] = [{"segment_id": "unsure.1", "note": line}]
        # the starter example is for a level-new result, which lists starter rules
        res = _with_starter(result) if "starter" in line.lower() else result
        vs = check(DraftReport.model_validate(d), res)
        # (a starter result needs the starter plan in the playbook: not this line's concern)
        skip = {"unknown_ref", "starter_rule_missing", "starter_target_missing"}
        assert [v for v in vs if v.code not in skip] == [], line
    # structural ruling: nets and deltas are signed in every example; |abs only on money lost
    from coach_engine.coach.resolve import LOSS_LIKE
    from coach_engine.coach.schema import REF_TOKEN
    refs = [(m.group(1), m.group(2)) for line in lines for m in REF_TOKEN.finditer(line)]
    money = [(r, mod) for r, mod in refs if r.endswith((".net", ".delta"))]
    assert len(money) >= 5 and all(mod is None for _, mod in money), money
    unsigned = [r for r, mod in refs if mod]
    assert unsigned and all(r.rsplit(".", 1)[-1] in LOSS_LIKE for r in unsigned), unsigned


def test_sdk_not_needed_with_an_injected_client(result, monkeypatch):
    import builtins
    real = builtins.__import__

    def guard(name, *a, **kw):
        if name == "anthropic" or name.startswith("anthropic."):
            raise AssertionError("anthropic imported on the fake-client path")
        return real(name, *a, **kw)

    monkeypatch.setattr(builtins, "__import__", guard)
    assert isinstance(write_report(result, None, None, client=FakeClient([_reply(_clean_json())])),
                      ResolvedReport)


def _sse(model: str, text: str) -> bytes:
    """A streamed Messages reply (thinking block, then the text in two deltas), as SSE."""
    half = len(text) // 2
    events = [
        ("message_start", {"type": "message_start", "message": {
            "id": "msg_test", "type": "message", "role": "assistant", "model": model, "content": [],
            "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}}),
        ("content_block_start", {"type": "content_block_start", "index": 0,
                                 "content_block": {"type": "thinking", "thinking": "", "signature": ""}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                 "delta": {"type": "signature_delta", "signature": "sig"}}),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        ("content_block_start", {"type": "content_block_start", "index": 1,
                                 "content_block": {"type": "text", "text": ""}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 1,
                                 "delta": {"type": "text_delta", "text": text[:half]}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 1,
                                 "delta": {"type": "text_delta", "text": text[half:]}}),
        ("content_block_stop", {"type": "content_block_stop", "index": 1}),
        ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                           "usage": {"output_tokens": 2}}),
        ("message_stop", {"type": "message_stop"}),
    ]
    return "".join(f"event: {name}\ndata: {json.dumps(data)}\n\n" for name, data in events).encode()


def test_real_sdk_request_over_a_mock_transport(result, monkeypatch):
    # The actual anthropic SDK builds and sends the request; a mock transport answers.
    # No network: checks the kwargs are ones the SDK accepts and that its reply parses.
    anthropic = pytest.importorskip("anthropic")
    httpx2 = pytest.importorskip("httpx2")
    bodies = []

    def handler(request):
        body = json.loads(request.content)
        bodies.append(body)
        return httpx2.Response(200, headers={"content-type": "text/event-stream"},
                               content=_sse(body["model"], _clean_json()))

    real = anthropic.Anthropic

    def fake_client(**kw):
        return real(api_key="test-key", max_retries=0,
                                   http_client=anthropic.DefaultHttpxClient(
                                       transport=httpx2.MockTransport(handler)))

    monkeypatch.setattr(anthropic, "Anthropic", fake_client)  # the default-client path, client=None
    out = write_report(result, None, None)
    assert isinstance(out, ResolvedReport)
    assert len(bodies) == 1
    body = bodies[0]
    assert body["model"] == "claude-opus-5-5"
    assert body["stream"] is True
    assert body["max_tokens"] >= 64000
    assert body["thinking"] == {"type": "adaptive"}
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert body["output_config"]["effort"] == "high"
    assert "tool_choice" not in body and "tools" not in body
    assert body["system"][0]["cache_control"] == {"type": "ephemeral"}


# --- phase 2 final review -------------------------------------------------------

def test_private_names_is_the_one_list_of_real_names(result):
    # T17 M3: writer and llm_view() share EngineResult.private_names()
    assert result.private_names() == {ACCT, COPY}
    assert all(isinstance(n, str) and n for n in result.private_names())


@pytest.mark.parametrize("name,mention", [
    ("Zoë-Ledger-55", "On Zoë-Ledger-55 I only trade the open"),   # T17 M2: non-ASCII name
    ("QUOKKA-LEDGER-73104", "On my quokka account I stop at noon"),  # a name token, any case
    ("Jane Doe Apex 1234", "Jane says: no trading after lunch"),
    ("Live Trading", "On live trading I stop at noon"),       # the full name, even of common words
    ("APEX-EVAL-50K", "My apex-eval-50k rules"),
    ("Rule Breaker", "The rule breaker account stops at noon"),
])
def test_context_naming_an_account_in_any_form_is_refused(result, name, mention):
    named = result.model_copy(update={"accounts": [result.accounts[0].model_copy(update={"account": name}),
                                                   *result.accounts[1:]]})
    client = FakeClient([])
    with pytest.raises(PrivacyError):
        write_report(named, TraderContext(stated_rules=[mention]), None, client=client)
    assert client.requests == []


def test_short_name_tokens_are_not_checked(result):
    # tokens under 4 characters ("Doe", "12") are too common to block a trader's words
    named = result.model_copy(update={"accounts": [result.accounts[0].model_copy(
        update={"account": "Jo Doe 12 ZXQWV"}), *result.accounts[1:]]})
    client = FakeClient([_reply(_clean_json())])
    out = write_report(named, TraderContext(stated_rules=["Doe a deer: stop after 12 noon"]), None,
                       client=client)
    assert isinstance(out, ResolvedReport)


def test_previous_report_naming_an_account_is_dropped_not_sent(result, caplog):
    # residual N2: a previous report that names an account is left out of the request
    # (count-only warning), so one bad report can't block the trader for good
    previous = resolve(DraftReport.model_validate_json(_clean_json()), result)
    previous = previous.model_copy(update={"headline": f"On {ACCT} you traded late."})
    client = FakeClient([_reply(_clean_json())])
    with caplog.at_level(logging.WARNING, logger="coach_engine.coach.writer"):
        out = write_report(result, None, previous, client=client)
    assert isinstance(out, ResolvedReport)
    sent = json.dumps(client.requests[0]["messages"], default=str)
    assert ACCT not in sent and "Previous report" not in sent
    assert "previous report" in caplog.text.lower() and ACCT not in caplog.text


def _named(result, name):
    return result.model_copy(update={"accounts": [result.accounts[0].model_copy(update={"account": name}),
                                                  *result.accounts[1:]]})


@pytest.mark.parametrize("name,mention", [
    ("Live Trading", "Stop delivering excuses; no trading after lunch"),   # "live" in "delivering"
    ("APEX-EVAL-50K", "Finish my evaluation before sizing up"),             # "eval" in "evaluation"
    ("Main Account 1", "One account only, the main one"),                    # stoplist tokens
    ("QUOKKA-LEDGER-73104", "Quokkas and ledgers are not my accounts"),     # tokens, whole words only
])
def test_common_words_and_substrings_of_account_names_are_not_refused(result, name, mention):
    client = FakeClient([_reply(_clean_json())])
    out = write_report(_named(result, name), TraderContext(stated_rules=[mention]), None, client=client)
    assert isinstance(out, ResolvedReport)
    assert mention in json.dumps(client.requests[0]["messages"], default=str, ensure_ascii=False)


@pytest.mark.parametrize("name,headline", [
    ("Main Account 1", "Your account netted {core.net} in the main session."),
    ("Rule Breaker", "Your rule held."),  # its JSON keys hold "rule"; only prose is scanned
    ("Live Trading", "You stopped delivering late trades."),
])
def test_previous_report_with_common_words_is_sent(result, name, headline):
    named = _named(result, name)
    draft = DraftReport.model_validate_json(_clean_json())
    previous = resolve(draft.model_copy(update={"headline": headline}), named)
    client = FakeClient([_reply(_clean_json())])
    assert isinstance(write_report(named, None, previous, client=client), ResolvedReport)
    sent = json.dumps(client.requests[0]["messages"], default=str, ensure_ascii=False)
    assert "Previous report" in sent and previous.headline in sent


def test_context_refusal_says_what_to_do(result):
    with pytest.raises(PrivacyError, match="trader context.*alias"):
        write_report(result, TraderContext(goals=[f"Grow {ACCT}"]), None, client=FakeClient([]))


def test_retry_sends_back_the_full_previous_content(result):
    # T17 M4: the assistant turn is the reply's content blocks, thinking included
    first = _reply(_digit_json())
    client = FakeClient([first, _reply(_clean_json())])
    assert isinstance(write_report(result, None, None, client=client), ResolvedReport)
    assistant = client.requests[1]["messages"][1]
    assert assistant["role"] == "assistant"
    assert [b.type for b in assistant["content"]] == ["thinking", "text"]
    assert assistant["content"][0].signature == "sig"
    assert assistant["content"][1].text == _digit_json()


def test_no_output_is_a_failed_attempt_retried_with_the_original_request(result):
    # T17 M5: a reply with no text block (thinking only)
    client = FakeClient([_reply(None), _reply(_clean_json())])
    out = write_report(result, None, None, client=client)
    assert isinstance(out, ResolvedReport)
    assert client.requests[1]["messages"] == client.requests[0]["messages"]
    held = write_report(result, None, None, client=FakeClient([_reply(None)] * 3))
    assert isinstance(held, HeldReport)
    assert [a.outcome for a in held.attempts] == ["no_output"] * 3


def test_resolve_error_is_never_shipped(result, monkeypatch):
    # T17 M5: if a draft passes check() but can't be resolved, it is a failed attempt
    import coach_engine.coach.writer as writer_mod
    monkeypatch.setattr(writer_mod, "check", lambda draft, res: [])
    bad = _clean()
    bad["headline"] = "Your net is {core.nope}."
    client = FakeClient([_reply(json.dumps(bad)), _reply(_clean_json())])
    out = write_report(result, None, None, client=client)
    assert isinstance(out, ResolvedReport)
    second = client.requests[1]["messages"]
    assert [m["role"] for m in second] == ["user", "assistant", "user"]
    assert "core.nope" in second[2]["content"] and "unresolvable" in second[2]["content"]
    held = write_report(result, None, None, client=FakeClient([_reply(json.dumps(bad))] * 3))
    assert isinstance(held, HeldReport)
    assert [a.outcome for a in held.attempts] == ["resolve_error"] * 3
    assert held.violations == [] and "core.nope" in held.attempts[-1].errors[0]


def test_real_sdk_retry_sends_thinking_blocks_back(result, monkeypatch):
    # T17 M4 over the real SDK: the second request's assistant turn holds the signed
    # thinking block and the text, as the SDK serializes response.content
    anthropic = pytest.importorskip("anthropic")
    httpx2 = pytest.importorskip("httpx2")
    bodies, replies = [], [_digit_json(), _clean_json()]

    def handler(request):
        body = json.loads(request.content)
        bodies.append(body)
        return httpx2.Response(200, headers={"content-type": "text/event-stream"},
                               content=_sse(body["model"], replies[len(bodies) - 1]))

    client = anthropic.Anthropic(api_key="test-key", max_retries=0, http_client=anthropic.DefaultHttpxClient(
        transport=httpx2.MockTransport(handler)))
    assert isinstance(write_report(result, None, None, client=client), ResolvedReport)
    assistant = bodies[1]["messages"][1]
    assert assistant["role"] == "assistant"
    assert [b["type"] for b in assistant["content"]] == ["thinking", "text"]
    assert assistant["content"][0]["signature"] == "sig"
    assert assistant["content"][1]["text"] == _digit_json()


# --- phase 2 residual N4: retries are append-only, so every thinking block keeps its prefix

def _digit_json_2() -> str:
    d = _clean()
    d["headline"] = "Your 4th trade and later cost you {find.1.impact|abs}; overall your net is {core.net}."
    return json.dumps(d)


def test_retries_append_to_the_transcript(result):
    client = FakeClient([_reply(_digit_json()), _reply(_digit_json_2()), _reply(_clean_json())])
    assert isinstance(write_report(result, None, None, client=client), ResolvedReport)
    first, second, third = (r["messages"] for r in client.requests)
    assert [m["role"] for m in third] == ["user", "assistant", "user", "assistant", "user"]
    assert third[:3] == second and second[:1] == first          # each request extends the last
    assert [b.text for b in third[1]["content"] if b.type == "text"] == [_digit_json()]
    assert [b.text for b in third[3]["content"] if b.type == "text"] == [_digit_json_2()]


@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens"])
def test_a_cut_off_reply_restarts_the_transcript(result, stop_reason):
    # [first, r1, f1] then a refusal/cut-off: the next call is [first] alone, never the cut-off reply
    client = FakeClient([_reply(_digit_json()), _reply(_clean_json()[:200], stop_reason),
                         _reply(_digit_json_2()), _reply(_clean_json())])
    assert isinstance(write_report(result, None, None, client=client, max_retries=3), ResolvedReport)
    msgs = [r["messages"] for r in client.requests]
    assert len(msgs[1]) == 3
    assert msgs[2] == msgs[0]
    assert msgs[3][:1] == msgs[0] and len(msgs[3]) == 3
    assert [b.text for b in msgs[3][1]["content"] if b.type == "text"] == [_digit_json_2()]


def test_real_sdk_third_call_sends_the_append_only_transcript(result):
    # over the real SDK: call 3 is exactly [first, reply 1, feedback 1, reply 2, feedback 2],
    # each reply's content (signed thinking block and text) unchanged
    anthropic = pytest.importorskip("anthropic")
    httpx2 = pytest.importorskip("httpx2")
    bodies, replies = [], [_digit_json(), _digit_json_2(), _clean_json()]

    def handler(request):
        body = json.loads(request.content)
        bodies.append(body)
        return httpx2.Response(200, headers={"content-type": "text/event-stream"},
                               content=_sse(body["model"], replies[len(bodies) - 1]))

    client = anthropic.Anthropic(api_key="test-key", max_retries=0, http_client=anthropic.DefaultHttpxClient(
        transport=httpx2.MockTransport(handler)))
    assert isinstance(write_report(result, None, None, client=client), ResolvedReport)
    assert len(bodies) == 3
    third = bodies[2]["messages"]
    assert [m["role"] for m in third] == ["user", "assistant", "user", "assistant", "user"]
    assert third[:3] == bodies[1]["messages"] and third[:1] == bodies[0]["messages"]
    for i, text in ((1, _digit_json()), (3, _digit_json_2())):
        assert third[i]["content"] == [
            {"type": "thinking", "thinking": "", "signature": "sig"},
            {"type": "text", "text": text},
        ]
    for i in (2, 4):
        assert isinstance(third[i]["content"], str) and "bare_digit" in third[i]["content"]
    # the cache breakpoint stays on the first turn only
    marked = [(i, j) for i, m in enumerate(third) if isinstance(m["content"], list)
              for j, b in enumerate(m["content"]) if "cache_control" in b]
    assert marked == [(0, len(third[0]["content"]) - 1)]


def test_system_prompt_money_examples_check_clean(result):
    # structural ruling: the prompt teaches |abs on losses and signed nets/deltas, and
    # each of its quoted examples passes the checker (the refused one is refused)
    import re
    s = system_prompt()
    money = s[s.index("Money and its sign:"):s.index("- Use only field ids")]
    for taught in ("cost you {find.1.impact|abs}", "your net was {core.net}",
                   "would have added {sim.cap_per_day.2.delta}"):
        assert taught in money, taught
    examples = [q for q in re.findall(r'"([^"]*\{[^"]*)"', money)]
    assert len(examples) >= 7, examples
    for ex in examples:
        d = _clean()
        d["headline"] = ex[0].upper() + ex[1:] + "."
        got = [v.code for v in check(DraftReport.model_validate(d), result) if v.path == "headline"]
        assert got == (["abs_not_allowed"] if "{core.net|abs}" in ex else []), (ex, got)


def test_system_prompt_teaches_unsigned_money_and_has_no_number_words():
    from coach_engine.coach.checker import _language
    s = system_prompt()
    assert "|abs" in s and "{find.1.impact|abs}" in s
    # T17 M7: outside its quoted list of banned words, the prompt writes no number words
    rules = s.split("# The no-numbers rule")[0] + s.split("# Report structure")[1]
    words = [m.group(0) for m in _language().numbers.finditer(_language().fixed_labels.sub(" ", rules))]
    assert [w for w in words if not any(c.isdigit() for c in w)] == [], words
    assert '"next 100"' not in s  # T16 M3: only "next 100 trades"


# --- ruling R3/R4: names matched on folded, compacted and digit-bounded forms -------

@pytest.mark.parametrize("name,mention", [
    # every refusal probe of the residual re-review (/tmp/rr2/probe_names.py)
    ("Zoë-Ledger-55", "On zoë-ledger-55 I stop"),
    ("Zoë-Ledger-55", unicodedata.normalize("NFD", "On Zoë-Ledger-55 I stop")),
    ("Zoë-Ledger-55", "On Zoë Ledger 55 I stop"),
    ("Zoë-Ledger-55", "On ZOË-LEDGER-55 I stop"),
    ("Zoë-Ledger-55", "my ledger account"),
    ("QUOKKA-LEDGER-73104", "account 73104 stops at noon"),
    ("QUOKKA-LEDGER-73104", "acct#73104 stops"),
    ("QUOKKA-LEDGER-73104", "acct73104 stops"),                # R3: digits glued to letters
    ("QUOKKA-LEDGER-73104", "QUOKKA_LEDGER_73104"),
    ("QUOKKA-LEDGER-73104", "quokkaledger73104"),              # compacted full name
    ("QUOKKA-LEDGER-73104", "73,104"),                         # thousands separator dropped
    ("QUOKKA-LEDGER-73104", "\uff17\uff13\uff11\uff10\uff14"),  # full-width digits (NFKD)
    ("Müller-Konto-2", "on müller's account"),
    ("Straße-9981", "on STRASSE-9981"),
    ("Straße-9981", "on strasse"),
    ("José-Núñez", "on jose-nunez"),                           # R4: accents folded
    ("Live Trading", "my live-trading account"),               # R4: stopword-only full names
    ("Live Trading", "my live  trading account"),
    ("APEX-EVAL-50K", "my apex eval 50k"),
    ("APEX-EVAL-50K", "apexeval50k"),
    ("ABC-123-456", "abc 123 456"),
    ("ABC-123-456", "ABC123456"),
    ("Jane Doe Apex 1234", "jane's rules"),
    ("Jane Doe Apex 1234", "Jane1234"),                        # R3
    ("O'Brien-7788", "obrien 7788"),
    ("Ivan-Иванов-4455", "иванов"),
    ("Ivan-Иванов-4455", "ИВАНОВ"),
    ("Trader-ΣΙΣΥΦΟΣ", "σισυφος"),
    ("Trader-ΣΙΣΥΦΟΣ", "σισυφοσ"),
])
def test_context_naming_an_account_in_a_variant_form_is_refused(result, name, mention):
    client = FakeClient([])
    with pytest.raises(PrivacyError):
        write_report(_named(result, name), TraderContext(stated_rules=[mention]), None, client=client)
    assert client.requests == []


@pytest.mark.parametrize("name,mention", [
    ("Main", "Stop for the remaining session"),          # a single word matches as a word only
    ("Ledger", "Knowledge restarts every Monday"),
    ("Rules Sim", "Sim days only"),                      # never compacted across the JSON keys
    ("Live Trading", "Deliver lively trades? no"),
    ("QUOKKA-LEDGER-73104", "Stop after 731 trades or 104 losses"),  # digit runs stay whole
    ("Jane Doe Apex 1234", "Janet trades after 12:34"),
])
def test_variant_matching_keeps_ordinary_words(result, name, mention):
    client = FakeClient([_reply(_clean_json())])
    out = write_report(_named(result, name), TraderContext(stated_rules=[mention]), None, client=client)
    assert isinstance(out, ResolvedReport)


@pytest.mark.parametrize("headline", [
    "On account 73104 you traded late.",
    "On quokka_ledger you traded late.",
    "On QUOKKA LEDGER you traded late.",
    "On acct73104 you traded late.",
    "On quokkaledger73104 you traded late.",
])
def test_previous_report_naming_an_account_in_a_variant_form_is_dropped(result, headline):
    named = _named(result, "QUOKKA-LEDGER-73104")
    previous = resolve(DraftReport.model_validate_json(_clean_json()).model_copy(
        update={"headline": headline}), named)
    client = FakeClient([_reply(_clean_json())])
    assert isinstance(write_report(named, None, previous, client=client), ResolvedReport)
    assert "Previous report" not in json.dumps(client.requests[0]["messages"], default=str)


def test_previous_report_with_a_name_in_an_id_is_dropped(result):
    # R4: a caller-built report may hold a name where resolve() puts engine ids
    named = _named(result, "QUOKKA-LEDGER-73104")
    previous = resolve(DraftReport.model_validate_json(_clean_json()), named)
    stat = previous.where_you_stand[0].model_copy(update={"field_id": "QUOKKA-LEDGER-73104"})
    previous = previous.model_copy(update={"where_you_stand": [stat]})
    client = FakeClient([_reply(_clean_json())])
    assert isinstance(write_report(named, None, previous, client=client), ResolvedReport)
    sent = json.dumps(client.requests[0]["messages"], default=str)
    assert "QUOKKA-LEDGER-73104" not in sent and "Previous report" not in sent


@pytest.mark.parametrize("where", ["finding", "rule", "target"])
def test_previous_report_with_a_name_in_a_display_field_is_dropped(result, where):
    # a caller-built report may hold a name in the display fields too
    named = _named(result, "QUOKKA-LEDGER-73104")
    previous = resolve(DraftReport.model_validate_json(_clean_json()), named)
    name = "QUOKKA-LEDGER-73104"
    if where == "finding":
        item = ResolvedFinding(finding_id="find.1", title="t", evidence="e",
                               cost=ResolvedStat(field_id="find.1.impact", display="$1"),
                               confidence_from="find.1.confidence", confidence_label=name)
        previous = previous.model_copy(update={"findings": [item]})
    elif where == "rule":
        item = ResolvedRule(rule={"kind": "max_size", "n": 1}, why="w", based_on=["find.1"], rule_text=name)
        previous = previous.model_copy(update={"playbook": [item]})
    else:
        item = ResolvedTarget(target_id="target.win_rate", why="w", target_display=name)
        previous = previous.model_copy(update={"next_100": [item]})
    client = FakeClient([_reply(_clean_json())])
    assert isinstance(write_report(named, None, previous, client=client), ResolvedReport)
    sent = json.dumps(client.requests[0]["messages"], default=str)
    assert name not in sent and "Previous report" not in sent


# --- report CLI track: usage per attempt ------------------------------------------

def _usage_reply(text, stop_reason="end_turn", inp=100, out=50, cache_write=0, cache_read=0):
    r = _reply(text, stop_reason)
    r.usage = SimpleNamespace(input_tokens=inp, output_tokens=out,
                              cache_creation_input_tokens=cache_write, cache_read_input_tokens=cache_read)
    return r


def test_traced_records_every_attempt_with_usage(result):
    from coach_engine.coach.writer import Usage, write_report_traced

    client = FakeClient([_usage_reply(_digit_json(), inp=1000, out=200, cache_write=900),
                         _usage_reply(_clean_json(), inp=30, out=210, cache_read=900)])
    traced = write_report_traced(result, None, None, client=client)
    assert isinstance(traced.report, ResolvedReport)
    assert traced.report == resolve(DraftReport.model_validate_json(_clean_json()), result)
    assert [a.outcome for a in traced.attempts] == ["violations", "passed"]
    assert [a.n for a in traced.attempts] == [1, 2]
    assert traced.attempts[0].usage == Usage(input_tokens=1000, output_tokens=200,
                                             cache_creation_input_tokens=900, cache_read_input_tokens=0)
    assert traced.attempts[1].usage == Usage(input_tokens=30, output_tokens=210,
                                             cache_creation_input_tokens=0, cache_read_input_tokens=900)
    assert traced.attempts[1].violations == [] and traced.attempts[1].errors == []


def test_traced_held_matches_write_report_and_carries_usage(result):
    from coach_engine.coach.writer import write_report_traced

    replies = [_usage_reply(None, "refusal", inp=10, out=0), _usage_reply("nope", inp=11, out=1),
               _usage_reply(_digit_json(), inp=12, out=2)]
    traced = write_report_traced(result, None, None, client=FakeClient(replies))
    assert isinstance(traced.report, HeldReport)
    assert traced.attempts == traced.report.attempts
    assert [a.outcome for a in traced.attempts] == ["refusal", "schema_error", "violations"]
    assert [a.usage.input_tokens for a in traced.attempts] == [10, 11, 12]
    # write_report returns the same held report
    held = write_report(result, None, None, client=FakeClient(replies))
    assert held == traced.report


def test_usage_is_none_when_the_reply_has_none(result):
    from coach_engine.coach.writer import write_report_traced

    traced = write_report_traced(result, None, None, client=FakeClient([_reply(_clean_json())]))
    assert [a.outcome for a in traced.attempts] == ["passed"]
    assert traced.attempts[0].usage is None


def test_usage_missing_cache_fields_count_as_zero(result):
    from coach_engine.coach.writer import Usage, write_report_traced

    r = _reply(_clean_json())
    r.usage = SimpleNamespace(input_tokens=5, output_tokens=7, cache_creation_input_tokens=None)
    traced = write_report_traced(result, None, None, client=FakeClient([r]))
    assert traced.attempts[0].usage == Usage(input_tokens=5, output_tokens=7)


def test_real_sdk_usage_reaches_the_attempt(result, monkeypatch):
    anthropic = pytest.importorskip("anthropic")
    httpx2 = pytest.importorskip("httpx2")
    from coach_engine.coach.writer import write_report_traced

    def handler(request):
        body = json.loads(request.content)
        return httpx2.Response(200, headers={"content-type": "text/event-stream"},
                               content=_sse(body["model"], _clean_json()))

    client = anthropic.Anthropic(api_key="test-key", max_retries=0,
                                 http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler)))
    traced = write_report_traced(result, None, None, client=client)
    assert isinstance(traced.report, ResolvedReport)
    # _sse: message_start usage input 1 / output 1, message_delta output 2
    assert traced.attempts[0].usage.input_tokens == 1
    assert traced.attempts[0].usage.output_tokens == 2
