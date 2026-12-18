"""`coach-engine compare`: the Task 19 model comparison harness.

    coach-engine compare RESULT_JSON [--context C] [--previous R]
        [--model M ...] [--runs N] [--out golden/model_choice.md] [--reports-dir DIR]

Writes the report RUNS times (default 3) with each model (default
claude-sonnet-5-5 and claude-opus-5-5, in that order; COACH_MODEL is not used
here, --model names them) and records per run: resolved / held / error, attempts
used, pass on first try, token usage summed over the attempts (response.usage),
estimated cost (PRICES) and wall time. The markdown summary goes to --out
(default golden/model_choice.md, gitignored: never commit it) and each run's
report JSON to --reports-dir (default golden/model_compare), so the
founder can read them and record a preference.

An Anthropic API error ends that run (recorded as "error", the error's type only)
and the next run starts. Exit 0 once the summary is written, 1 on bad input, a
context that names a real account, or when no run completed. The console gets one
line per model (counts and cost) and nothing from the report.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from coach_engine import report_cli
from coach_engine.coach.resolve import ResolvedReport
from coach_engine.coach.writer import TraderContext, Usage, write_report_traced
from coach_engine.result import EngineResult, PrivacyError


@dataclass(frozen=True)
class Price:
    """USD per million tokens."""
    input: Decimal
    output: Decimal
    cache_read: Decimal = Decimal("0.05")  # x the input price


PRICES: dict[str, Price] = {
    "claude-opus-5-5": Price(input=Decimal(4), output=Decimal(20)),
    "claude-sonnet-5-5": Price(input=Decimal(2), output=Decimal(10)),
}
CACHE_WRITE = Decimal("1.25")  # x the input price (5-minute cache)
DEFAULT_MODELS = ("claude-sonnet-5-5", "claude-opus-5-5")
DEFAULT_RUNS = 3
DEFAULT_OUT = "golden/model_choice.md"
DEFAULT_REPORTS = "golden/model_compare"
_MTOK = Decimal(1_000_000)

clock = time.perf_counter  # replaced in tests


def _sum(usages: list[Usage | None]) -> Usage:
    return Usage(**{k: sum(getattr(u, k) for u in usages if u is not None) for k in Usage.model_fields})


def cost(model: str, usages: list[Usage | None]) -> Decimal | None:
    """Estimated USD for the calls, or None when the model has no price in PRICES."""
    price = PRICES.get(model)
    if price is None:
        return None
    u = _sum(usages)
    return (u.input_tokens * price.input
            + u.cache_creation_input_tokens * price.input * CACHE_WRITE
            + u.cache_read_input_tokens * price.input * price.cache_read
            + u.output_tokens * price.output) / _MTOK


@dataclass
class RunRecord:
    model: str
    run: int  # 1-based, per model
    status: str  # "resolved" | "held" | "error"
    attempts: int  # calls completed (for an error run: before the error)
    first_try: bool
    usage: Usage
    cost: Decimal | None
    wall_s: float
    outcomes: list[str] = field(default_factory=list)
    error: str | None = None  # the API error's type, for an error run
    report_json: str | None = None


def run_models(result: EngineResult, context: TraderContext | None, previous: ResolvedReport | None,
               models: list[str], runs: int, client: Any) -> list[RunRecord]:
    """Each model RUNS times, in order. PrivacyError and non-API errors propagate."""
    records: list[RunRecord] = []
    for model in models:
        for i in range(1, runs + 1):
            start = clock()
            try:
                traced = write_report_traced(result, context, previous, client=client, model=model)
            except PrivacyError:
                raise
            except Exception as e:
                if not (report_cli.is_api_error(e) or isinstance(e, report_cli.ReportInputError)):
                    raise
                partial = getattr(e, "partial_attempts", [])  # attempts completed (and billed) before it
                usages = [a.usage for a in partial]
                records.append(RunRecord(model, i, "error", len(partial), False, _sum(usages),
                                         cost(model, usages), clock() - start,
                                         outcomes=[a.outcome for a in partial], error=type(e).__name__))
                continue
            wall = clock() - start
            usages = [a.usage for a in traced.attempts]
            resolved = isinstance(traced.report, ResolvedReport)
            records.append(RunRecord(
                model, i, "resolved" if resolved else "held", len(traced.attempts),
                resolved and len(traced.attempts) == 1, _sum(usages), cost(model, usages), wall,
                outcomes=[a.outcome for a in traced.attempts],
                report_json=report_cli.report_json(traced.report)))
    return records


def _with_model(report_json: str, model: str) -> str:
    return json.dumps({"model": model, **json.loads(report_json)}, indent=2)


def _money(v: Decimal | None) -> str:
    return "n/a" if v is None else f"${v:.4f}"


def _mean(xs: list[Any]) -> Any:
    return sum(xs) / len(xs) if xs else None


def _rate(k: int, n: int) -> str:
    return f"{k}/{n} ({k / n:.0%})" if n else "0/0"


@dataclass(frozen=True)
class _ModelSummary:
    model: str
    runs: int
    resolved: int
    held: int
    errors: int
    first_try: int
    mean_attempts: float | None
    mean_input: float | None
    mean_output: float | None
    mean_cost: Decimal | None
    total_cost: Decimal | None
    mean_wall: float | None


def _summarise(model: str, recs: list[RunRecord]) -> _ModelSummary:
    done = [r for r in recs if r.status != "error"]
    costs = [r.cost for r in done]
    priced = bool(recs) and all(r.cost is not None for r in recs)
    # the total also counts what error runs were billed before they failed
    total = sum((r.cost for r in recs), Decimal(0)) if priced else None  # type: ignore[arg-type]
    mean = sum((r.cost for r in done), Decimal(0)) / len(done) if priced and done else None  # type: ignore[arg-type]
    return _ModelSummary(
        model=model, runs=len(recs),
        resolved=sum(r.status == "resolved" for r in recs), held=sum(r.status == "held" for r in recs),
        errors=sum(r.status == "error" for r in recs), first_try=sum(r.first_try for r in recs),
        mean_attempts=_mean([r.attempts for r in done]),
        mean_input=_mean([r.usage.input_tokens + r.usage.cache_creation_input_tokens
                          + r.usage.cache_read_input_tokens for r in done]),
        mean_output=_mean([r.usage.output_tokens for r in done]),
        mean_cost=mean, total_cost=total,
        mean_wall=_mean([r.wall_s for r in done]))


def _num(v: float | None, fmt: str) -> str:
    return "n/a" if v is None else format(v, fmt)


def summary_markdown(records: list[RunRecord], models: list[str], runs: int, source: str) -> str:
    sums = [_summarise(m, [r for r in records if r.model == m]) for m in models]
    lines = [
        "# Model choice (Task 19)",
        "",
        f"Generated {date.today().isoformat()} by `coach-engine compare` from `{source}`.",
        f"Runs per model: {runs}. Pass on first try = resolved with one call. Costs are estimates"
        " from the price table below and response.usage.",
        "",
        "| Model | Runs | Resolved | Held | Errors | Pass on first try | Mean attempts"
        " | Mean input tok | Mean output tok | Mean cost | Total cost | Mean wall time |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for s in sums:
        lines.append(
            f"| {s.model} | {s.runs} | {s.resolved} | {s.held} | {s.errors} | {_rate(s.first_try, s.runs)}"
            f" | {_num(s.mean_attempts, '.2f')} | {_num(s.mean_input, '.0f')} | {_num(s.mean_output, '.0f')}"
            f" | {_money(s.mean_cost)} | {_money(s.total_cost)} | {_num(s.mean_wall, '.1f')} s |")
    lines += [
        "",
        "## Runs",
        "",
        "| Model | Run | Status | Attempts | First try | Input tok | Cache write tok | Cache read tok"
        " | Output tok | Cost | Wall time | Outcomes |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in records:
        if r.status == "error":
            u = r.usage
            lines.append(f"| {r.model} | {r.run} | error | {r.attempts} | no | {u.input_tokens}"
                         f" | {u.cache_creation_input_tokens} | {u.cache_read_input_tokens} | {u.output_tokens}"
                         f" | {_money(r.cost)} | {r.wall_s:.1f} s | {', '.join([*r.outcomes, str(r.error)])} |")
            continue
        u = r.usage
        lines.append(
            f"| {r.model} | {r.run} | {r.status} | {r.attempts} | {'yes' if r.first_try else 'no'}"
            f" | {u.input_tokens} | {u.cache_creation_input_tokens} | {u.cache_read_input_tokens}"
            f" | {u.output_tokens} | {_money(r.cost)} | {r.wall_s:.1f} s | {', '.join(r.outcomes)} |")
    priced = [s for s in sums if s.mean_cost is not None]
    cheaper = min(priced, key=lambda s: s.mean_cost).model if priced else "n/a (no priced model completed)"
    lines += [
        "",
        "## Prices used (USD per million tokens, input / output)",
        "",
        *[f"- {m}: ${p.input} / ${p.output}" for m, p in PRICES.items()],
        f"- cache writes at {CACHE_WRITE}x input, cache reads at "
        + ", ".join(sorted({f"{p.cache_read}x" for p in PRICES.values()})) + " input",
        "- Total cost includes the partial usage of error runs (calls billed before the error);"
        " means cover completed runs only.",
        "",
        "## Decision",
        "",
        f"Cheaper on this input: {cheaper}. Default to the cheaper model unless the founder prefers"
        " the other's report (reports are in the reports directory next to this file).",
        "",
        "Founder preference: _(to fill in after reading the reports)_",
        "",
    ]
    return "\n".join(lines)


def _positive(text: str) -> int:
    try:
        n = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number") from None
    if n < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return n


def add_parser(sub: Any) -> None:
    c = sub.add_parser("compare", help="run the report N times per model; write a markdown summary")
    report_cli.add_input_args(c)
    c.add_argument("--model", action="append", dest="models", metavar="M",
                   help=f"model to compare; repeatable (default: {', '.join(DEFAULT_MODELS)})")
    c.add_argument("--runs", type=_positive, default=DEFAULT_RUNS, help="runs per model (default 3)")
    c.add_argument("--out", default=DEFAULT_OUT, help=f"markdown summary path (default {DEFAULT_OUT})")
    c.add_argument("--reports-dir", help=f"each run's report JSON (default {DEFAULT_REPORTS})")
    c.set_defaults(func=run)


def _error(msg: str) -> int:
    print(f"coach-engine: error: {msg}", file=sys.stderr)
    return 1


def run(args: argparse.Namespace) -> int:
    models = args.models or list(DEFAULT_MODELS)
    try:
        result, context, previous = report_cli.load_inputs(args.result, args.context, args.previous)
        records = run_models(result, context, previous, models, args.runs, report_cli.LazyClient())
    except (report_cli.ReportInputError, PrivacyError) as e:
        return _error(str(e))
    out = Path(args.out)
    reports = Path(args.reports_dir) if args.reports_dir else Path(DEFAULT_REPORTS)
    for what, path in (("--out", out), ("reports directory", reports)):
        if "golden" not in path.resolve().parts:
            print(f"coach-engine: warning: {what} {path} is not under golden/ (git-ignored); it holds"
                  " trader-derived data: keep it out of commits", file=sys.stderr)
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(summary_markdown(records, models, args.runs, Path(args.result).name), encoding="utf-8")
        done = [r for r in records if r.report_json is not None]
        if done:
            reports.mkdir(parents=True, exist_ok=True)
        for r in done:
            (reports / f"{r.model}-run{r.run}.json").write_text(
                _with_model(r.report_json, r.model) + "\n", encoding="utf-8")
    except OSError as e:
        return _error(f"cannot write {e.filename}: {e.strerror}")
    for m in models:
        s = _summarise(m, [r for r in records if r.model == m])
        print(f"{m}: {s.resolved}/{s.runs} resolved, {s.first_try}/{s.runs} first try,"
              f" {s.errors} error(s), total cost {_money(s.total_cost)}")
    print(f"wrote {out} and {len(done)} report(s) in {reports}")
    if not done:
        return _error("no run completed (see the error column in the summary)")
    return 0
