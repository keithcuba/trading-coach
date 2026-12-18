# Trading Coach

Coaching reports for futures day traders, built from their own fills exports.

- Design: docs/superpowers/specs/2026-12-15-trading-coach-design.md
- Plan: docs/superpowers/plans/2026-12-15-trading-coach-plan.md

## Running the engine and the coach

Everything runs from `engine/` with [uv](https://docs.astral.sh/uv/):

```sh
cd engine
uv run pytest -q                       # the test suite (no network, no API key)

# 1. fills export(s) -> EngineResult JSON (no API call)
uv run coach-engine analyze ../golden/fills.csv --platform auto -o ../golden/result.json

# 2. EngineResult -> checked coaching report (calls Claude)
uv run coach-engine report ../golden/result.json --out ../golden/report.json \
    [--context context.json] [--previous ../golden/old_report.json] [--model claude-sonnet-5-5]

# 3. model comparison (Task 19): 3 runs each of claude-sonnet-5-5 and claude-opus-5-5
uv run coach-engine compare ../golden/result.json --out ../golden/model_choice.md
```

- `report` and `compare` call the Anthropic API, so they need `ANTHROPIC_API_KEY`
  set in the environment (or a login from `ant auth login`). `analyze` and the
  tests never do.
- The model is `--model`, else the `COACH_MODEL` environment variable, else
  `claude-opus-5-5`. `compare` ignores `COACH_MODEL`: pass `--model` (repeatable)
  to choose what it compares, and `--runs N` to change the 3 runs per model.
- `report` exits 0 with the resolved report JSON, 2 with
  `{"status": "held", "violations": [...], "attempts": [...]}` when no attempt
  passed the checker, and 1 on bad input or an API error. `--context` takes
  `{"stated_rules": [...], "goals": [...]}`; a context that names a real
  account is refused.
- `compare` writes a markdown summary (pass-on-first-try rate, attempts, tokens,
  estimated cost, wall time) and each run's report (with a `model` field) under
  `golden/model_compare/`. Keep its output in `golden/`, which is gitignored: it is built from
  trader data and is never committed.
