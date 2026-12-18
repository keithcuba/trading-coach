"""`coach-engine report`: an EngineResult JSON -> a checked report JSON.

    coach-engine report RESULT_JSON [--context CONTEXT_JSON] [--previous REPORT_JSON]
        [--model M] [--out PATH]

RESULT_JSON is what `coach-engine analyze -o` writes. CONTEXT_JSON is a
TraderContext ({"stated_rules": [...], "goals": [...]}); REPORT_JSON is an earlier
resolved report written by this command. The model is --model, else env
COACH_MODEL, else the writer's default.

A resolved report is written as the ResolvedReport JSON (exit 0); it can be passed
back as --previous next time. A held report is written as {"status": "held",
"violations": [...], "attempts": [...]} (exit 2): its violations are the last
attempt's, so they are empty when the last failure was a refusal, a cut-off or a
parse error; the attempts show each call's outcome, errors and token usage. Bad
input, a context that names a real account, or an Anthropic API error exits 1 with
one line on stderr. Nothing but the report itself is printed: no trader data, no
llm_view(); the writer logs counts and codes only.

The real Anthropic client (which needs ANTHROPIC_API_KEY or `ant auth login`) is
built only by make_client, only when the first call is made; tests replace
make_client with a fake.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Callable, TypeVar

from pydantic import BaseModel, ValidationError

from coach_engine.coach.resolve import ResolvedReport
from coach_engine.coach.writer import HeldReport, TraderContext
from coach_engine.result import EngineResult, PrivacyError

M = TypeVar("M", bound=BaseModel)


class ReportInputError(Exception):
    """Bad input to report/compare: one line on stderr, exit status 1."""


def anthropic_client() -> Any:
    import anthropic  # only here: the one place the real SDK client is made

    client = anthropic.Anthropic()
    # the SDK builds a client without credentials and only raises a bare TypeError at the first call
    if not (client.api_key or client.auth_token or client.credentials or client.custom_auth):
        raise ReportInputError("no Anthropic credentials: set ANTHROPIC_API_KEY or run `ant auth login`")
    return client


make_client: Callable[[], Any] = anthropic_client  # the seam tests replace


class LazyClient:
    """Calls make_client() on first use of .messages, so input and privacy errors
    show without a key, and a key error only once a call is due."""

    def __init__(self) -> None:
        self._client: Any = None

    @property
    def messages(self) -> Any:
        if self._client is None:
            self._client = make_client()
        return self._client.messages


def is_api_error(e: BaseException) -> bool:
    """An error raised by the anthropic SDK (network, auth, rate limit, a 400)."""
    return type(e).__module__.split(".")[0] == "anthropic"


def describe_api_error(e: BaseException) -> str:
    """Error type plus status code and request id when it has them; never the message."""
    extra = []
    if getattr(e, "status_code", None) is not None:
        extra.append(f"status {e.status_code}")  # type: ignore[attr-defined]
    if getattr(e, "request_id", None):
        extra.append(f"request id {e.request_id}")  # type: ignore[attr-defined]
    return type(e).__name__ + (f" ({', '.join(extra)})" if extra else "")


def _load(path: Path, model: type[M], what: str) -> M:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ReportInputError(f"{what} not found: {path}") from None
    except OSError as e:
        raise ReportInputError(f"cannot read {what} {path}: {e.strerror}") from None
    except UnicodeDecodeError:
        raise ReportInputError(f"bad {what} {path}: not UTF-8 text") from None
    try:
        return model.model_validate_json(text)
    except ValidationError as e:
        # no input values in the message: they may be trader data
        err = e.errors(include_input=False, include_url=False)[0]
        loc = ".".join(str(p) for p in err["loc"]) or "(top level)"
        raise ReportInputError(f"bad {what} {path}: {loc}: {err['msg']}"
                               f" ({e.error_count()} problem(s))") from None


def load_inputs(result: str, context: str | None,
                previous: str | None) -> tuple[EngineResult, TraderContext | None, ResolvedReport | None]:
    return (_load(Path(result), EngineResult, "result JSON"),
            _load(Path(context), TraderContext, "context JSON") if context else None,
            _load(Path(previous), ResolvedReport, "previous report JSON") if previous else None)


def report_json(report: ResolvedReport | HeldReport) -> str:
    if isinstance(report, HeldReport):
        return json.dumps({"status": "held", **report.model_dump(mode="json")}, indent=2)
    return report.model_dump_json(indent=2)


def add_input_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("result", metavar="RESULT_JSON", help="EngineResult JSON from `coach-engine analyze`")
    p.add_argument("--context", metavar="CONTEXT_JSON",
                   help='trader context: {"stated_rules": [...], "goals": [...]}')
    p.add_argument("--previous", metavar="REPORT_JSON", help="the previous resolved report")


def add_parser(sub: Any) -> None:
    r = sub.add_parser("report", help="EngineResult JSON -> checked report JSON (calls Claude)")
    add_input_args(r)
    r.add_argument("--model", help="Claude model (default: env COACH_MODEL, else the writer's default)")
    r.add_argument("--out", help="write the report JSON here instead of stdout")
    r.set_defaults(func=run)


def _error(msg: str) -> int:
    print(f"coach-engine: error: {msg}", file=sys.stderr)
    return 1


def run(args: argparse.Namespace) -> int:
    from coach_engine.coach import writer

    try:
        result, context, previous = load_inputs(args.result, args.context, args.previous)
        report = writer.write_report(result, context, previous, client=LazyClient(), model=args.model)
    except ReportInputError as e:
        return _error(str(e))
    except PrivacyError as e:
        return _error(str(e))
    except Exception as e:
        if is_api_error(e):
            return _error(f"Anthropic API: {describe_api_error(e)}")
        raise
    text = report_json(report) + "\n"
    try:
        if args.out:
            Path(args.out).write_text(text, encoding="utf-8")
        else:
            sys.stdout.write(text)
    except OSError as e:
        return _error(f"cannot write {args.out}: {e.strerror}")
    if isinstance(report, HeldReport):
        print(f"coach-engine: report held after {len(report.attempts)} attempt(s)", file=sys.stderr)
        return 2
    return 0
