"""`coach-engine compare` (Task 19 Step 1 harness): N report runs per model, a markdown summary.

End to end with the fake client: no network, no API key.
"""

import json
from decimal import Decimal
from itertools import count

import pytest

from coach_engine import compare, report_cli
from coach_engine.cli import main
from coach_engine.coach.writer import Usage
from coach_engine.result import EngineResult, analyze
from test_result import infos, make_fills, pattern_days
from test_writer import ACCT, COPY, FakeClient, _clean_json, _digit_json, _reply, _usage_reply

SONNET, OPUS = "claude-sonnet-5-5", "claude-opus-5-5"


@pytest.fixture(scope="module")
def result() -> EngineResult:
    return analyze(make_fills(pattern_days(), accounts=(ACCT, COPY)), infos(ACCT, COPY))


@pytest.fixture
def result_path(result, tmp_path):
    p = tmp_path / "result.json"
    p.write_text(result.to_json())
    return p


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    monkeypatch.delenv("COACH_MODEL", raising=False)
    ticks = count()
    monkeypatch.setattr(compare, "clock", lambda: next(ticks) * 2.5)  # every run takes 2.5 s

    def no_real_client():
        raise AssertionError("the real Anthropic client was requested in a test")

    monkeypatch.setattr(report_cli, "make_client", no_real_client)


def use(monkeypatch, replies) -> FakeClient:
    client = FakeClient(replies)
    monkeypatch.setattr(report_cli, "make_client", lambda: client)
    return client


def ok():
    return _usage_reply(_clean_json(), inp=1000, out=500)


def bad():
    return _usage_reply(_digit_json(), inp=1000, out=500)


def test_cost_from_the_price_table():
    assert compare.PRICES[OPUS] == compare.Price(input=Decimal(4), output=Decimal(20))
    assert compare.PRICES[SONNET] == compare.Price(input=Decimal(2), output=Decimal(10))
    mtok = 1_000_000
    assert compare.cost(OPUS, [Usage(input_tokens=mtok, output_tokens=mtok)]) == Decimal(24)
    assert compare.cost(SONNET, [Usage(input_tokens=mtok), Usage(output_tokens=mtok)]) == Decimal(12)
    # cache writes at 1.25x input, cache reads at 0.05x input (both models)
    assert compare.cost(SONNET, [Usage(cache_creation_input_tokens=mtok,
                                       cache_read_input_tokens=mtok)]) == Decimal("2.60")
    assert compare.cost("claude-fable-5-2", [Usage(input_tokens=1)]) is None
    assert compare.cost(SONNET, [None]) == 0


def test_end_to_end_two_models_three_runs(result, result_path, tmp_path, capsys, monkeypatch):
    # sonnet: retry-then-pass, pass, pass; opus: pass, pass, held (3 failures)
    client = use(monkeypatch, [bad(), ok(), ok(), ok(), ok(), ok(), bad(), bad(), bad()])
    out = tmp_path / "golden" / "model_choice.md"
    monkeypatch.chdir(tmp_path)
    code = main(["compare", str(result_path), "--out", str(out)])
    stdout, stderr = capsys.readouterr()
    assert code == 0, stderr
    assert [r["model"] for r in client.requests] == [SONNET] * 4 + [OPUS] * 5

    md = out.read_text()
    assert md.startswith("# Model choice")
    assert "Runs per model: 3" in md
    # summary rows: model | runs | resolved | held | errors | first try | mean attempts | ... | mean cost | total
    sonnet_row = next(line for line in md.splitlines() if line.startswith(f"| {SONNET} | 3 |"))
    opus_row = next(line for line in md.splitlines() if line.startswith(f"| {OPUS} | 3 |"))
    assert "| 3 | 0 | 0 | 2/3 (67%) | 1.33 |" in sonnet_row
    assert "$0.0093" in sonnet_row and "$0.0280" in sonnet_row  # mean, total: 0.014 + 0.007 + 0.007
    assert "| 2 | 1 | 0 | 2/3 (67%) | 1.67 |" in opus_row
    assert "$0.0233" in opus_row and "$0.0700" in opus_row  # 0.014 + 0.014 + 0.042
    assert "2.5 s" in sonnet_row
    # per-run rows
    assert f"| {SONNET} | 1 | resolved | 2 | no | 2000 | 0 | 0 | 1000 | $0.0140 | 2.5 s | violations, passed |" in md
    assert f"| {OPUS} | 3 | held | 3 | no | 3000 | 0 | 0 | 1500 | $0.0420 | 2.5 s |" in md
    assert "Cheaper on this input: " + SONNET in md
    assert "Founder preference:" in md
    assert "$2 / $10" in md and "$4 / $20" in md  # the prices used
    assert "cache reads at 0.05x input" in md

    # every run's report is kept next to the summary for the founder to read
    reports = tmp_path / "golden" / "model_compare"
    assert sorted(p.name for p in reports.iterdir()) == sorted(
        f"{m}-run{i}.json" for m in (SONNET, OPUS) for i in (1, 2, 3))
    assert json.loads((reports / f"{OPUS}-run3.json").read_text())["status"] == "held"
    assert "headline" in json.loads((reports / f"{SONNET}-run1.json").read_text())

    # nothing private, no report text, on the console or in the summary
    for text in (stdout, stderr, md):
        for name in (ACCT, COPY, "QUOKKA", "WOMBAT"):
            assert name not in text
        assert json.dumps(result.llm_view(), sort_keys=True) not in text
        assert "core.net" not in text
    assert SONNET in stdout and "3/3 resolved" in stdout


def test_defaults_out_path_and_reports_dir(result_path, tmp_path, capsys, monkeypatch):
    use(monkeypatch, [ok()] * 6)
    monkeypatch.chdir(tmp_path)
    assert main(["compare", str(result_path)]) == 0
    md = (tmp_path / "golden" / "model_choice.md").read_text()
    assert f"| {SONNET} | 3 | 3 | 0 | 0 | 3/3 (100%) |" in md
    assert f"| {OPUS} | 3 | 3 | 0 | 0 | 3/3 (100%) |" in md
    assert len(list((tmp_path / "golden" / "model_compare").iterdir())) == 6
    assert json.loads(next((tmp_path / "golden" / "model_compare").glob(f"{SONNET}-run1.json")).read_text()
                      )["model"] == SONNET


def test_models_runs_and_reports_dir_flags(result_path, tmp_path, capsys, monkeypatch):
    client = use(monkeypatch, [ok(), ok()])
    monkeypatch.setenv("COACH_MODEL", OPUS)  # compare names its models; the env var is not used
    out = tmp_path / "mc.md"
    code = main(["compare", str(result_path), "--model", "claude-fable-5-2", "--model", SONNET,
                 "--runs", "1", "--out", str(out), "--reports-dir", str(tmp_path / "r")])
    assert code == 0
    assert [r["model"] for r in client.requests] == ["claude-fable-5-2", SONNET]
    md = out.read_text()
    assert "| claude-fable-5-2 | 1 | 1 | 0 | 0 | 1/1 (100%) | 1.00 |" in md
    assert "n/a" in md  # no price for fable: cost unknown, never guessed
    assert sorted(p.name for p in (tmp_path / "r").iterdir()) == [
        "claude-fable-5-2-run1.json", f"{SONNET}-run1.json"]


def test_api_error_is_recorded_and_the_rest_continue(result_path, tmp_path, capsys, monkeypatch):
    class RateLimitError(Exception):
        pass

    RateLimitError.__module__ = "anthropic._exceptions"
    replies = iter([RateLimitError("slow down"), ok()])

    class Client:
        def __init__(self):
            self.messages = self

        def stream(self, **kw):
            r = next(replies)
            if isinstance(r, Exception):
                raise r
            return FakeClient([r]).stream(**kw)

    monkeypatch.setattr(report_cli, "make_client", Client)
    out = tmp_path / "mc.md"
    assert main(["compare", str(result_path), "--model", SONNET, "--runs", "2", "--out", str(out)]) == 0
    md = out.read_text()
    assert f"| {SONNET} | 1 | error |" in md and "RateLimitError" in md
    assert f"| {SONNET} | 2 | resolved | 1 | yes |" in md
    assert f"| {SONNET} | 2 | 1 | 0 | 1 | 1/2 (50%) |" in md


def test_every_run_failing_exits_1_but_writes_the_summary(result_path, tmp_path, capsys, monkeypatch):
    class AuthenticationError(Exception):
        pass

    AuthenticationError.__module__ = "anthropic._exceptions"

    def no_key():
        raise AuthenticationError("no key")

    monkeypatch.setattr(report_cli, "make_client", no_key)
    out = tmp_path / "mc.md"
    assert main(["compare", str(result_path), "--runs", "1", "--out", str(out)]) == 1
    assert "AuthenticationError" in out.read_text()
    assert "no run completed" in capsys.readouterr().err


def test_context_naming_an_account_exits_1_before_any_call(result_path, tmp_path, capsys, monkeypatch):
    client = use(monkeypatch, [])
    ctx = tmp_path / "ctx.json"
    ctx.write_text(json.dumps({"stated_rules": [f"never on {ACCT}"]}))
    out = tmp_path / "mc.md"
    assert main(["compare", str(result_path), "--context", str(ctx), "--out", str(out)]) == 1
    assert client.requests == [] and not out.exists()
    err = capsys.readouterr().err
    assert ACCT not in err and "QUOKKA" not in err


def test_bad_input_and_bad_runs_exit_1(tmp_path, capsys, monkeypatch):
    use(monkeypatch, [])
    assert main(["compare", str(tmp_path / "missing.json")]) == 1
    with pytest.raises(SystemExit) as e:
        main(["compare", str(tmp_path / "x.json"), "--runs", "0"])
    assert e.value.code == 1


def test_run_models_records_attempts_tokens_and_time(result, monkeypatch):
    client = FakeClient([_usage_reply(_digit_json(), inp=10, out=5, cache_write=100),
                         _usage_reply(_clean_json(), inp=20, out=6, cache_read=100), _reply(_clean_json())])
    recs = compare.run_models(result, None, None, [SONNET], 2, client)
    assert [(r.model, r.run, r.status, r.attempts, r.first_try) for r in recs] == [
        (SONNET, 1, "resolved", 2, False), (SONNET, 2, "resolved", 1, True)]
    assert recs[0].usage == Usage(input_tokens=30, output_tokens=11,
                                  cache_creation_input_tokens=100, cache_read_input_tokens=100)
    assert recs[0].outcomes == ["violations", "passed"]
    assert recs[0].wall_s == 2.5
    assert recs[1].usage == Usage()  # the reply carried no usage


def test_cache_read_price_is_per_model():
    assert compare.PRICES[OPUS].cache_read == Decimal("0.05")
    assert compare.PRICES[SONNET].cache_read == Decimal("0.05")
    assert compare.cost(OPUS, [Usage(cache_read_input_tokens=1_000_000)]) == Decimal("0.20")


def test_saved_report_json_has_the_model(result_path, tmp_path, capsys, monkeypatch):
    use(monkeypatch, [ok(), bad(), bad(), bad()])
    out = tmp_path / "golden" / "mc.md"
    monkeypatch.chdir(tmp_path)
    assert main(["compare", str(result_path), "--model", SONNET, "--model", OPUS, "--runs", "1",
                 "--out", str(out)]) == 0
    reports = tmp_path / "golden" / "model_compare"
    resolved = json.loads((reports / f"{SONNET}-run1.json").read_text())
    held = json.loads((reports / f"{OPUS}-run1.json").read_text())
    assert resolved["model"] == SONNET and "headline" in resolved
    assert held["model"] == OPUS and held["status"] == "held"


def test_reports_default_under_golden_even_with_out_elsewhere(result_path, tmp_path, capsys, monkeypatch):
    use(monkeypatch, [ok()])
    monkeypatch.chdir(tmp_path)
    assert main(["compare", str(result_path), "--model", SONNET, "--runs", "1", "--out", "mc.md"]) == 0
    assert (tmp_path / "golden" / "model_compare" / f"{SONNET}-run1.json").exists()
    assert not (tmp_path / "model_compare").exists()
    assert "not under golden/" in capsys.readouterr().err  # --out is outside golden/: warned


def test_no_warning_when_everything_is_under_golden(result_path, tmp_path, capsys, monkeypatch):
    use(monkeypatch, [ok()])
    monkeypatch.chdir(tmp_path)
    assert main(["compare", str(result_path), "--model", SONNET, "--runs", "1"]) == 0
    assert "golden" not in capsys.readouterr().err


def test_explicit_reports_dir_outside_golden_is_warned(result_path, tmp_path, capsys, monkeypatch):
    use(monkeypatch, [ok()])
    monkeypatch.chdir(tmp_path)
    assert main(["compare", str(result_path), "--model", SONNET, "--runs", "1",
                 "--reports-dir", "reps"]) == 0
    assert "not under golden/" in capsys.readouterr().err


def test_api_error_mid_run_keeps_the_usage_already_billed(result, monkeypatch):
    class APIConnectionError(Exception):
        pass

    APIConnectionError.__module__ = "anthropic._exceptions"
    ok_client = FakeClient([bad()])

    class Client:
        def __init__(self):
            self.messages = self
            self.n = 0

        def stream(self, **kw):
            self.n += 1
            if self.n == 1:
                return ok_client.stream(**kw)
            raise APIConnectionError("down")

    recs = compare.run_models(result, None, None, [SONNET], 1, Client())
    r = recs[0]
    assert r.status == "error" and r.error == "APIConnectionError"
    assert r.attempts == 1 and r.outcomes == ["violations"]
    assert r.usage == Usage(input_tokens=1000, output_tokens=500)
    assert r.cost == Decimal("0.007")


def test_error_run_cost_is_in_the_totals(result_path, tmp_path, capsys, monkeypatch):
    class APIConnectionError(Exception):
        pass

    APIConnectionError.__module__ = "anthropic._exceptions"
    first = FakeClient([bad()])

    class Client:
        def __init__(self):
            self.messages = self
            self.n = 0

        def stream(self, **kw):
            self.n += 1
            if self.n == 1:
                return first.stream(**kw)
            raise APIConnectionError("down")

    monkeypatch.setattr(report_cli, "make_client", Client)
    out = tmp_path / "golden" / "mc.md"
    assert main(["compare", str(result_path), "--model", SONNET, "--runs", "1", "--out", str(out)]) == 1
    md = out.read_text()
    row = next(line for line in md.splitlines() if line.startswith(f"| {SONNET} | 1 | 0 | 0 | 1 |"))
    assert "$0.0070" in row  # the billed first attempt of the failed run counts in the total
    assert f"| {SONNET} | 1 | error | 1 | no | 1000 | 0 | 0 | 500 | $0.0070 |" in md
    assert "Total cost includes the partial usage of error runs" in md


def test_missing_credentials_is_an_error_row_and_the_summary_is_written(result_path, tmp_path, capsys,
                                                                       monkeypatch):
    _no_credentials(monkeypatch)
    out = tmp_path / "golden" / "mc.md"
    assert main(["compare", str(result_path), "--runs", "2", "--out", str(out)]) == 1
    md = out.read_text()
    assert f"| {SONNET} | 1 | error |" in md and "ReportInputError" in md
    err = capsys.readouterr().err
    assert "no run completed" in err and "Traceback" not in err


def _no_credentials(monkeypatch):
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
