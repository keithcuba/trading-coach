"""`coach-engine report`: EngineResult JSON -> checked report JSON (phase 2 CLI).

The Anthropic client comes from coach_engine.report_cli.make_client; every test
replaces it with a fake (no network, no API key, the SDK never imported).
"""

import builtins
import json

import pytest

from coach_engine import report_cli
from coach_engine.cli import main
from coach_engine.coach.resolve import ResolvedReport, resolve
from coach_engine.coach.schema import DraftReport
from coach_engine.result import EngineResult, analyze
from test_result import infos, make_fills, pattern_days
from test_writer import ACCT, COPY, FakeClient, _clean_json, _digit_json, _reply, _usage_reply


@pytest.fixture(scope="module")
def result() -> EngineResult:
    return analyze(make_fills(pattern_days(), accounts=(ACCT, COPY)), infos(ACCT, COPY))


@pytest.fixture
def result_path(result, tmp_path):
    p = tmp_path / "result.json"
    p.write_text(result.to_json() + "\n")
    return p


class Factory:
    """Stands in for report_cli.make_client: hands out one FakeClient, counts calls."""

    def __init__(self, replies):
        self.client = FakeClient(replies)
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return self.client


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    monkeypatch.delenv("COACH_MODEL", raising=False)

    def no_real_client():
        raise AssertionError("the real Anthropic client was requested in a test")

    monkeypatch.setattr(report_cli, "make_client", no_real_client)


def use(monkeypatch, replies) -> Factory:
    f = Factory(replies)
    monkeypatch.setattr(report_cli, "make_client", f)
    return f


def run(args, capsys):
    code = main(args)
    out, err = capsys.readouterr()
    return code, out, err


def _assert_private(text: str, result: EngineResult):
    for name in (ACCT, COPY, "QUOKKA", "WOMBAT"):
        assert name not in text
    assert json.dumps(result.llm_view(), sort_keys=True) not in text


def test_resolved_report_written_to_out(result, result_path, tmp_path, capsys, monkeypatch):
    f = use(monkeypatch, [_reply(_digit_json()), _reply(_clean_json())])
    out_path = tmp_path / "report.json"
    code, out, err = run(["report", str(result_path), "--out", str(out_path)], capsys)
    assert code == 0, err
    assert out == ""
    report = ResolvedReport.model_validate_json(out_path.read_text())
    assert report == resolve(DraftReport.model_validate_json(_clean_json()), result)
    assert report.footer.endswith("Not investment advice.")
    assert f.calls == 1 and len(f.client.requests) == 2
    _assert_private(err, result)


def test_resolved_report_to_stdout_without_out(result, result_path, capsys, monkeypatch):
    use(monkeypatch, [_reply(_clean_json())])
    code, out, err = run(["report", str(result_path)], capsys)
    assert code == 0, err
    assert ResolvedReport.model_validate_json(out) == resolve(
        DraftReport.model_validate_json(_clean_json()), result)
    assert err == ""


def test_held_report_exit_2_with_violations_and_attempts(result, result_path, tmp_path, capsys, monkeypatch):
    use(monkeypatch, [_usage_reply(_digit_json())] * 3)
    out_path = tmp_path / "held.json"
    code, out, err = run(["report", str(result_path), "--out", str(out_path)], capsys)
    assert code == 2
    data = json.loads(out_path.read_text())
    assert data["status"] == "held"
    assert data["violations"] and {v["code"] for v in data["violations"]} == {"bare_digit"}
    assert [a["outcome"] for a in data["attempts"]] == ["violations"] * 3
    assert data["attempts"][0]["usage"]["input_tokens"] == 100
    assert "held" in err
    _assert_private(out + err, result)
    assert "412" not in err  # the draft's text never reaches the logs


def test_held_after_refusals_shows_attempts_with_empty_violations(result_path, capsys, monkeypatch):
    use(monkeypatch, [_reply(None, "refusal"), _reply("not json"), _reply(None, "max_tokens")])
    code, out, _ = run(["report", str(result_path)], capsys)
    assert code == 2
    data = json.loads(out)
    assert data["status"] == "held" and data["violations"] == []
    assert [a["outcome"] for a in data["attempts"]] == ["refusal", "schema_error", "max_tokens"]
    assert data["attempts"][1]["errors"]


def test_model_flag_and_env(result_path, capsys, monkeypatch):
    f = use(monkeypatch, [_reply(_clean_json())] * 3)
    run(["report", str(result_path)], capsys)
    assert f.client.requests[-1]["model"] == "claude-opus-5-5"
    monkeypatch.setenv("COACH_MODEL", "claude-sonnet-5-5")
    run(["report", str(result_path)], capsys)
    assert f.client.requests[-1]["model"] == "claude-sonnet-5-5"
    run(["report", str(result_path), "--model", "claude-fable-5-2"], capsys)
    assert f.client.requests[-1]["model"] == "claude-fable-5-2"


def test_context_and_previous_are_sent(result, result_path, tmp_path, capsys, monkeypatch):
    ctx = tmp_path / "ctx.json"
    ctx.write_text(json.dumps({"stated_rules": ["Only the first hour"], "goals": ["Keep my cap"]}))
    prev = tmp_path / "prev.json"
    prev.write_text(resolve(DraftReport.model_validate_json(_clean_json()), result).model_dump_json())
    f = use(monkeypatch, [_reply(_clean_json())])
    code, _, err = run(["report", str(result_path), "--context", str(ctx), "--previous", str(prev)], capsys)
    assert code == 0, err
    text = "\n".join(b["text"] for b in f.client.requests[0]["messages"][0]["content"])
    assert "Only the first hour" in text and "Previous report" in text


def _bad(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text)
    return str(p)


@pytest.mark.parametrize("case", ["missing", "not_json", "not_result", "bad_context", "held_previous",
                                  "missing_context"])
def test_bad_input_exits_1_before_any_client(case, result_path, tmp_path, capsys, monkeypatch):
    f = use(monkeypatch, [])
    args = {
        "missing": ["report", str(tmp_path / "nope.json")],
        "not_json": ["report", _bad(tmp_path, "r.json", "{not json")],
        "not_result": ["report", _bad(tmp_path, "r.json", '{"meta": {}}')],
        "bad_context": ["report", str(result_path), "--context",
                        _bad(tmp_path, "c.json", '{"stated_rules": [], "account": "x"}')],
        "held_previous": ["report", str(result_path), "--previous",
                          _bad(tmp_path, "p.json", '{"status": "held", "violations": [], "attempts": []}')],
        "missing_context": ["report", str(result_path), "--context", str(tmp_path / "nope.json")],
    }[case]
    code, out, err = run(args, capsys)
    assert code == 1
    assert out == ""
    assert err.startswith("coach-engine: error: ") and err.count("\n") == 1
    assert f.calls == 0


def test_context_naming_an_account_exits_1_without_the_name(result, result_path, tmp_path, capsys,
                                                            monkeypatch):
    f = use(monkeypatch, [])
    ctx = tmp_path / "ctx.json"
    ctx.write_text(json.dumps({"stated_rules": [f"On {ACCT} I only trade the open"]}))
    code, out, err = run(["report", str(result_path), "--context", str(ctx)], capsys)
    assert code == 1 and out == ""
    assert "alias" in err
    _assert_private(err, result)
    assert f.calls == 0 and f.client.requests == []


def test_usage_error_exits_1(capsys):
    with pytest.raises(SystemExit) as e:
        main(["report"])
    assert e.value.code == 1
    assert "RESULT_JSON" in capsys.readouterr().err


def test_api_error_exits_1_with_one_line(result_path, capsys, monkeypatch):
    class APIConnectionError(Exception):
        pass

    APIConnectionError.__module__ = "anthropic._exceptions"

    class Exploding:
        messages = None

        def __init__(self):
            self.messages = self

        def stream(self, **kw):
            raise APIConnectionError("Connection error.")

    monkeypatch.setattr(report_cli, "make_client", Exploding)
    code, out, err = run(["report", str(result_path)], capsys)
    assert code == 1 and out == ""
    assert err == "coach-engine: error: Anthropic API: APIConnectionError\n"


def test_api_error_prints_type_and_status_and_request_id_only(result_path, capsys, monkeypatch):
    class APIStatusError(Exception):
        status_code = 400
        request_id = "req_123"

    APIStatusError.__module__ = "anthropic._exceptions"

    class Exploding:
        def __init__(self):
            self.messages = self

        def stream(self, **kw):
            raise APIStatusError("QUOKKA appears in this server message")

    monkeypatch.setattr(report_cli, "make_client", Exploding)
    code, out, err = run(["report", str(result_path)], capsys)
    assert code == 1
    assert err == "coach-engine: error: Anthropic API: APIStatusError (status 400, request id req_123)\n"
    assert "QUOKKA" not in err


def test_missing_credentials_exits_1_with_one_line(result_path, capsys, monkeypatch):
    # the real factory and SDK over a mock transport, env cleared: no network, no key
    anthropic = pytest.importorskip("anthropic")
    httpx2 = pytest.importorskip("httpx2")
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.delenv(var, raising=False)

    def handler(request):
        raise AssertionError("a request was sent without credentials")

    real = anthropic.Anthropic
    monkeypatch.setattr(anthropic, "Anthropic", lambda: real(
        max_retries=0, http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler))))
    monkeypatch.setattr(report_cli, "make_client", report_cli.anthropic_client)
    code, out, err = run(["report", str(result_path)], capsys)
    assert code == 1 and out == ""
    assert err.startswith("coach-engine: error: no Anthropic credentials") and err.count("\n") == 1


def test_other_errors_propagate(result_path, capsys, monkeypatch):
    class Broken:
        def __init__(self):
            self.messages = self

        def stream(self, **kw):
            raise RuntimeError("bug")

    monkeypatch.setattr(report_cli, "make_client", Broken)
    with pytest.raises(RuntimeError):
        main(["report", str(result_path)])


def test_sdk_never_imported_with_a_fake_factory(result_path, capsys, monkeypatch):
    use(monkeypatch, [_reply(_clean_json())])
    real = builtins.__import__

    def guard(name, *a, **kw):
        if name == "anthropic" or name.startswith("anthropic."):
            raise AssertionError("anthropic imported on the fake-client path")
        return real(name, *a, **kw)

    monkeypatch.setattr(builtins, "__import__", guard)
    code, _, err = run(["report", str(result_path)], capsys)
    assert code == 0, err


def test_real_factory_imports_the_sdk_lazily(monkeypatch):
    # the default make_client builds anthropic.Anthropic() only when called
    anthropic = pytest.importorskip("anthropic")
    made = []
    stub = type("Stub", (), {"api_key": "k", "auth_token": None, "credentials": None, "custom_auth": None})()
    monkeypatch.setattr(anthropic, "Anthropic", lambda: made.append(1) or stub)
    assert report_cli.anthropic_client() is stub and made == [1]


def test_client_created_only_when_a_call_is_made(result, result_path, tmp_path, capsys, monkeypatch):
    # a context that fails the privacy check never creates a client (no key needed to see the error)
    f = use(monkeypatch, [])
    ctx = tmp_path / "ctx.json"
    ctx.write_text(json.dumps({"goals": [f"grow {COPY}"]}))
    assert run(["report", str(result_path), "--context", str(ctx)], capsys)[0] == 1
    assert f.calls == 0


def test_real_sdk_through_the_cli_over_a_mock_transport(result, result_path, capsys, monkeypatch):
    # the default factory, the real SDK and a mock transport: no network, no real key
    anthropic = pytest.importorskip("anthropic")
    httpx2 = pytest.importorskip("httpx2")
    from test_writer import _sse

    def handler(request):
        body = json.loads(request.content)
        return httpx2.Response(200, headers={"content-type": "text/event-stream"},
                               content=_sse(body["model"], _clean_json()))

    real = anthropic.Anthropic
    monkeypatch.setattr(anthropic, "Anthropic", lambda: real(
        api_key="test-key", max_retries=0,
        http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler))))
    monkeypatch.setattr(report_cli, "make_client", report_cli.anthropic_client)
    code, out, err = run(["report", str(result_path), "--model", "claude-sonnet-5-5"], capsys)
    assert code == 0, err
    assert ResolvedReport.model_validate_json(out) == resolve(
        DraftReport.model_validate_json(_clean_json()), result)
