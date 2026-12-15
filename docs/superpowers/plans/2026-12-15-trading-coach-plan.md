# Trading Coach Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship v1 of the Coach: a trader uploads a fills export and gets a checked, numbers-backed coaching report, then tracks progress against it across 100-trade cycles.

**Architecture:** A deterministic Python engine (`engine/`) turns fills into trades, decisions, metrics, segment cuts, rule simulations and target candidates, and emits one `EngineResult` JSON in which every value has a stable field id. A Python coach step (`engine/src/coach_engine/coach/`) asks Claude for a structured report that cites field ids instead of writing numbers. A checker rejects anything unresolvable or out of bounds, then resolves ids into display strings. A Next.js + Postgres web app (`web/`) handles accounts, uploads, jobs, the report page and billing. It runs the Python pipeline as a separate worker service.

**Tech Stack:** Python 3.12, pandas, numpy, pydantic v2, pytest, uv, anthropic SDK; TypeScript, Next.js (App Router), Postgres (Neon), Drizzle ORM, Clerk (auth), Stripe, Playwright (PDF + e2e); Render for the Python worker, Vercel for the web app.

**Spec:** `docs/superpowers/specs/2026-12-15-trading-coach-design.md` (approved 2026-12-15 with the review fixes in its §13). Section numbers below (§) refer to it.

## How the plan is cut

The work comes in five phases. Each phase ships something that works and can be tested on its own:

| Phase | Delivers | Gate before the next phase |
|---|---|---|
| 1. Engine + golden test | `coach-engine analyze` CLI: fills CSV → `EngineResult` JSON | The founder hand-checks the golden figures, and `golden/differences.md` is written |
| 2. Coach + checker | `coach-engine report` CLI: `EngineResult` → checked report JSON | The founder reads the golden report next to the 3R plan and accepts it |
| 3. Web app | Sign up → upload → preview → report → PDF/share → delete data | e2e upload-to-report test runs in under 5 minutes |
| 4. Tracking + cycles | Adopted rules, adherence, progress, cycle review | Replay test: two uploads, then a cycle review |
| 5. Billing + launch | Stripe, legal copy, more parsers | The lawyer has signed off on the framing |

**Inputs still owed by the founder:** the fills export and the platform it came from (blocks Task 4 and Task 13). Start the lawyer review in week 1, because it sets the banned-language list (Task 16) and the starter defaults (Task 18). Neither input blocks Tasks 1–3 or 5–12.

## Global Constraints

- **Every task follows one cycle:** write the listed tests, run them and see them fail, implement, run them and see them pass, then commit. Engine command: `cd engine && uv run pytest <test file> -v`. Web command: `cd web && pnpm vitest run <file>`.
- A trade is one position from flat back to flat. A reversal fill closes one trade and opens the next. A trade's size is its maximum open quantity (§9.1).
- **Scratch:** `|gross| <= round-trip costs`, tested first. Then win = net > 0 and loss = net < 0 (§9.1).
- Win rate, average win, average loss, reward to risk and break-even all use non-scratch trades only. Net P&L, expectancy, costs and profit factor use all trades (§9.1).
- All timestamps are stored in `America/New_York`. Source time zone is confirmed per upload (§8.2).
- Trading day = CME session date: a fill at or after 18:00 ET belongs to the next calendar day's session (§9.1).
- Trader-level stats count **decisions**. A decision's dollar result and size are averages per account it reached (§9.1).
- **1R** = the stated stop in points × point value, per contract. Fallback: |median net loss| per contract. Every R value carries `r_source: "stated" | "median_loss"` (§6).
- The engine is the only source of numbers. The coach writes field refs `{field.id}`, never digits (§9.3, §9.4).
- Never commit the founder's export or any real trader data. `golden/` is gitignored and lives only on the founder's machine or in a private bucket.
- Only `EngineResult` (no raw fills, no account numbers) is sent to the Anthropic API (§6).
- Every report ends with the footer "Not investment advice." The final wording comes from the lawyer (Task 27).
- No stop-size, profit-target, setup or market-direction rules, anywhere (§4).
- Confidence thresholds are the same for every trader (§9.2).

## Review Focus

1. **Position still open at the end of a file** (e.g. the export was cut mid-trade): drop the partial trade from stats, list it in the upload warnings, and complete it when the next upload brings the closing fill. Test in Task 5.
2. **No losses, or no wins, in a set** (new traders, thin segments): reward to risk, break-even and profit factor return `None` and render as "n/a", never raising or showing ∞. Test in Task 7.
3. **Overlapping uploads** (the same week exported twice, once with IDs and once without): fills are deduped and trade counts don't change. Test in Task 3.
4. **Wrong source time zone** (a NinjaTrader file in CT taken as ET): the cluster warning fires, and confirming CT shifts every entry by one hour. Test in Task 3.
5. **Contract rollover** (MESH6 → MESM6 in one history): stats group by root (MES), but a trade never spans two expiries. A position in H6 and a fill in M6 are separate positions. Test in Task 5.

---

# Phase 1: Engine and golden test

## Repository layout (Phase 1–2)

```
engine/
  pyproject.toml                      # package coach_engine, script coach-engine
  src/coach_engine/
    models.py        # Fill, Leg, Trade, Decision, AccountInfo (pydantic)
    contracts.py     # CONTRACT_SPECS, parse_symbol()
    timeutil.py      # to_eastern(), trading_day(), tz_cluster_warning()
    parsers/
      base.py        # Parser protocol, ParseResult, registry, detect()
      mapped.py      # column-mapping parser (fallback)
      <platform>.py  # founder's platform (Task 4)
    ingest.py        # dedupe(), merge_history()
    reconstruct.py   # build_trades()
    classify.py      # classify()
    decisions.py     # group_decisions()
    drawdown.py      # account_drawdown()
    metrics.py       # core_metrics()
    segments.py      # SEGMENTERS, build_segments()
    stats.py         # chance_baseline(), bootstrap_diff_ci(), confidence()
    simulate.py      # RuleSpec types, apply_rule(), simulate_rules()
    targets.py       # target_candidates()
    result.py        # EngineResult, FieldRegistry, analyze()
    cli.py           # coach-engine analyze | report
  tests/
    fixtures/        # hand-built CSVs, each with its expected values in the test
golden/              # gitignored: founder export, expected.yaml, differences.md
```

Fixture conventions used by every engine test: instrument MES (point value $5, tick 0.25 = $1.25), commission **$1.00 per contract per side** unless the test says otherwise. So a 1-lot round trip costs $2.00.

### Task 1: Scaffold, models and contract specs

**Files:**
- Create: `engine/pyproject.toml`, `engine/src/coach_engine/models.py`, `engine/src/coach_engine/contracts.py`, `.gitignore` (contains `golden/`)
- Test: `engine/tests/test_contracts.py`

**Interfaces:**
- Produces:
  - `Fill(account: str, symbol: str, root: str, expiry: str, side: Literal["B","S"], qty: int, price: Decimal, ts: datetime  # tz-aware ET, commission: Decimal | None, fill_id: str | None, order_id: str | None)`
  - `Leg(entry_ts, exit_ts, entry_price, exit_price, qty, gross_usd: Decimal)`
  - `Trade(id: str, account: str, root: str, expiry: str, direction: Literal["long","short"], entry_ts, exit_ts, max_qty: int, legs: list[Leg], gross_usd: Decimal, costs_usd: Decimal, net_usd: Decimal, points_per_contract: Decimal, trading_day: date, outcome: Literal["win","loss","scratch"] | None)`
  - `Decision(id: str, trade_ids: list[str], accounts: list[str], root, direction, entry_ts, exit_ts, trading_day, size: Decimal, gross_usd: Decimal, costs_usd: Decimal, net_usd: Decimal, points_per_contract: Decimal, outcome, n_in_day: int)`
  - `AccountInfo(account: str, kind: Literal["sim","eval","funded","live"], commission_per_side: Decimal | None, drawdown_limit_usd: Decimal | None, drawdown_type: Literal["eod","intraday_trailing","static"] | None)`
  - `ContractSpec(root, tick_size: Decimal, tick_value: Decimal, point_value: Decimal)`, `CONTRACT_SPECS: dict[str, ContractSpec]`
  - `parse_symbol(symbol: str) -> tuple[str, str]  # (root, expiry "YYYY-MM")`

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize("root,tick,tick_val,pv", [
  ("MES","0.25","1.25","5"), ("ES","0.25","12.50","50"), ("MNQ","0.25","0.50","2"),
  ("NQ","0.25","5.00","20"), ("MYM","1","0.50","0.5"), ("YM","1","5.00","5"),
  ("M2K","0.1","0.50","5"), ("RTY","0.1","5.00","50"), ("CL","0.01","10.00","1000"),
  ("MCL","0.01","1.00","100"), ("GC","0.1","10.00","100"), ("MGC","0.1","1.00","10")])
def test_contract_specs(root, tick, tick_val, pv): ...  # compare as Decimal

def test_parse_symbol_variants():
    assert parse_symbol("MESH6") == ("MES", "2026-03")
    assert parse_symbol("MES 03-26") == ("MES", "2026-03")   # NinjaTrader style
    assert parse_symbol("MESM26") == ("MES", "2026-06")
    with pytest.raises(UnknownSymbol): parse_symbol("ZZZH6")
```

- [ ] **Step 2: Run and see fail.** `uv run pytest tests/test_contracts.py -v`. Expected: ImportError.
- [ ] **Step 3: Implement** models (pydantic v2, `Decimal` for all money and prices) and `contracts.py`. Month codes are F G H J K M N Q U V X Z. A 1-digit year resolves to the nearest decade at or after 2020.
- [ ] **Step 4: Run and see pass.**
- [ ] **Step 5: Commit** `engine: scaffold, models, contract specs`

### Task 2: Time zones and trading day

**Files:** Create `engine/src/coach_engine/timeutil.py`. Test `engine/tests/test_timeutil.py`.

**Interfaces:**
- Produces:
  - `to_eastern(naive_or_aware: datetime, source_tz: str) -> datetime`
  - `trading_day(ts_et: datetime) -> date`
  - `tz_cluster_warning(first_entries_et: list[datetime]) -> str | None`

- [ ] **Step 1: Tests**

```python
def test_chicago_to_eastern_across_dst():
    assert to_eastern(datetime(2026,3,9,8,30), "America/Chicago") == datetime(2026,3,9,9,30, tzinfo=ET)
    assert to_eastern(datetime(2026,1,5,8,30), "America/Chicago") == datetime(2026,1,5,9,30, tzinfo=ET)
def test_trading_day_overnight():
    assert trading_day(datetime(2026,3,2,19,0,tzinfo=ET)) == date(2026,3,3)
    assert trading_day(datetime(2026,3,2,17,59,tzinfo=ET)) == date(2026,3,2)
    assert trading_day(datetime(2026,3,6,18,30,tzinfo=ET)) == date(2026,3,9)   # Friday evening -> Monday session
def test_cluster_warning_fires_when_shifted_an_hour():
    early = [datetime(2026,3,d,8,35,tzinfo=ET) for d in range(2,20)]  # looks like CT read as ET
    assert "hour" in tz_cluster_warning(early)
def test_cluster_warning_silent_on_normal_open():
    assert tz_cluster_warning([datetime(2026,3,d,9,33,tzinfo=ET) for d in range(2,20)]) is None
```

- [ ] **Step 2: Run and see fail.**
- [ ] **Step 3: Implement** with `zoneinfo`.
  - Weekend rule: a Friday-evening or Saturday timestamp rolls forward to Monday's session.
  - Cluster rule: count each day's first entry in three windows, [08:30, 09:30), [09:30, 10:30) and [10:30, 11:30) ET. Warn when an off-hour window has at least 2× the count of the 09:30 window and at least 5 entries.
- [ ] **Step 4: Run and see pass.** **Step 5: Commit** `engine: time zones and trading day`

### Task 3: Column-mapped parser, dedupe and merge

**Files:**
- Create `parsers/base.py`, `parsers/mapped.py`, `ingest.py`, fixtures `tests/fixtures/mapped_basic.csv`, `tests/fixtures/overlap_a.csv`, `tests/fixtures/overlap_b_noids.csv`
- Test: `tests/test_mapped_parser.py`, `tests/test_ingest.py`

**Interfaces:**
- Produces:
  - `ColumnMap(account, symbol, side, qty, price, timestamp, commission: str | None, fill_id: str | None, order_id: str | None, timestamp_format: str, side_values: dict[str, Literal["B","S"]])`
  - `ParseResult(fills: list[Fill], warnings: list[str], unreadable_rows: list[int])`
  - `Parser` protocol: `name: str`, `default_tz: str`, `sniff(header: list[str]) -> bool`, `parse(path: Path, source_tz: str) -> ParseResult`
  - `parse_mapped(path, cmap: ColumnMap, source_tz) -> ParseResult`
  - `detect(path) -> Parser | None`
  - `fill_fingerprint(f: Fill) -> str  # sha256 of account|symbol|side|qty|price|ts-to-the-second`
  - `dedupe(existing: list[Fill], new: list[Fill]) -> tuple[list[Fill], int]  # (merged, n_dropped)`

- [ ] **Step 1: Tests**
  - `test_mapped_parses_rows_and_flags_bad_ones`: a 6-row fixture with one bad price gives 5 fills and `unreadable_rows == [4]`.
  - `test_mapped_commission_missing_is_none`
  - `test_dedupe_by_fill_id`
  - `test_dedupe_by_fingerprint_when_ids_missing`: overlap_a (10 fills with IDs) plus overlap_b_noids (the same last 4 fills without IDs, plus 3 new) gives 13 merged and `n_dropped == 4`. *(Review Focus 3)*
  - `test_ct_file_shift`: parsing mapped_basic with `source_tz="America/Chicago"` puts every `ts` exactly one hour later than with `"America/New_York"`. *(Review Focus 4)*
- [ ] **Step 2: Run and see fail.**
- [ ] **Step 3: Implement.** A fingerprint match also needs an ID match when both sides have IDs, so two real fills at the same second and price with different IDs are kept.
- [ ] **Step 4: Run and see pass.** **Step 5: Commit** `engine: column-mapped parser and dedupe`

### Task 4: Founder's platform parser *(blocked until the export arrives)*

**Files:**
- Create `parsers/<platform>.py` and `tests/fixtures/<platform>_sample.csv`. The fixture is a 10–20 row **anonymized** excerpt of the founder's file: account renamed `ACC1`, prices kept.
- Test: `tests/test_<platform>_parser.py`

**Interfaces:**
- Consumes: the `Parser` protocol and `ParseResult` from Task 3.
- Produces: `<Platform>Parser`, registered in `parsers/base.py`.

- [ ] **Step 1: Tests**
  - `test_sniff_true_on_sample_header`
  - `test_parse_sample_row_count_and_first_fill`: exact account, symbol, side, qty, price and ET timestamp of row 1, copied by hand from the file.
  - `test_commission_column_or_none`
  - `test_default_tz`: the platform's export time zone, confirmed with the founder.
- [ ] **Step 2–4:** fail, implement, pass. Run the full parser on the real export locally and check that zero rows are unreadable.
- [ ] **Step 5: Commit** (fixture is anonymized) `engine: <platform> parser`

### Task 5: Trade reconstruction and outcome classification

**Files:**
- Create `reconstruct.py`, `classify.py`, fixtures `recon_*.csv`
- Test: `tests/test_reconstruct.py`

**Interfaces:**
- Consumes: `Fill`, `CONTRACT_SPECS`, `trading_day`
- Produces:
  - `build_trades(fills: list[Fill], commission_per_side: dict[str, Decimal]) -> tuple[list[Trade], list[OpenPosition]]`
  - `classify(t: Trade) -> Literal["win","loss","scratch"]`
  - `OpenPosition(account, root, expiry, qty, since_ts)`

- [ ] **Step 1: Tests (values computed by hand with the fixture conventions):**

```python
def test_simple_round_trip():          # B1 @5000.00, S1 @5002.00
    t, = trades; assert (t.gross_usd, t.costs_usd, t.net_usd, t.outcome) == (D("10"), D("2"), D("8"), "win")
def test_scale_in():                   # B1 @5000, B1 @4999, S2 @5001
    t, = trades; assert t.max_qty == 2 and t.gross_usd == D("15") and t.costs_usd == D("4")
    assert t.net_usd == D("11") and t.points_per_contract == D("1.5") and len(t.legs) == 2
def test_reversal_splits_fill_and_commission():   # B1 @5000, S2 @5001, B1 @5003
    t1, t2 = trades
    assert (t1.direction, t1.gross_usd, t1.costs_usd, t1.net_usd) == ("long", D("5"), D("2"), D("3"))
    assert (t2.direction, t2.gross_usd, t2.costs_usd, t2.net_usd) == ("short", D("-10"), D("2"), D("-12"))
def test_scratch():                    # B1 @5000.00, S1 @5000.25: gross 1.25 <= costs 2
    assert trades[0].outcome == "scratch" and trades[0].net_usd == D("-0.75")
def test_partial_fills_one_order_one_trade():   # B3 as fills of 1,1,1 (same order_id), S3 as 2,1
    assert len(trades) == 1 and trades[0].max_qty == 3
def test_open_position_at_end_reported_not_traded():   # Review Focus 1
    trades, open_ = build_trades([B1@5000, S1@5001, B1@5002], ...)
    assert len(trades) == 1 and open_[0].qty == 1
def test_rollover_positions_are_separate():            # Review Focus 5
    # B1 MESH6, then S1 MESM6: two open positions, zero trades
def test_file_commission_overrides_account_default(): ...
```

- [ ] **Step 2: Run and see fail.**
- [ ] **Step 3: Implement.**
  - Group by (account, root, expiry) and process in timestamp order, using FIFO lots.
  - A fill's commission is split pro-rata by contracts between the closing and opening parts.
  - Use the file's commission when it is present. Otherwise use `commission_per_side[account]` × contracts.
  - `trading_day` comes from the entry timestamp.
- [ ] **Step 4: Run and see pass.** **Step 5: Commit** `engine: trade reconstruction and scratches`

### Task 6: Copied-trade decisions and per-account drawdown

**Files:**
- Create `decisions.py`, `drawdown.py`
- Test: `tests/test_decisions.py`, `tests/test_drawdown.py`

**Interfaces:**
- Consumes: `Trade`, `AccountInfo`
- Produces:
  - `group_decisions(trades: list[Trade], accounts: dict[str, AccountInfo], window_s: int = 5) -> list[Decision]`
  - `account_drawdown(trades: list[Trade], info: AccountInfo, start_balance: Decimal) -> DrawdownReport(max_dd_eod, max_dd_realized, est_intraday_trailing: Decimal | None, is_estimate: bool, breached: bool)`

- [ ] **Step 1: Tests**
  - `test_copies_collapse`: A has B1 @5000.00 09:31:00 and S1 @5002.00 09:35:00, net 8. B has B1 @5000.25 09:31:02 and S1 @5001.75 09:35:01, net 5.5. Expect one decision with `net_usd == D("6.75")`, `points_per_contract == D("1.75")` and `accounts == ["A","B"]`.
  - `test_6s_apart_not_grouped`
  - `test_opposite_direction_not_grouped`
  - `test_partial_copy_averages_over_accounts_reached`: three accounts, the trade reached two of them, so the decision averages two trades.
  - `test_sim_excluded_by_default`
  - `test_n_in_day_counts_decisions`: two copied trades plus one solo trade gives decisions numbered 1 and 2 that day.
  - `test_intraday_trailing_marked_estimate`: `is_estimate is True` and the EOD figure is exact for a 3-day hand sequence.
- [ ] **Step 2–4:** fail, implement, pass. A trade joins a group when it has the same root and direction and its entry is within `window_s` of the group's first entry. Each account can appear at most once per group.
- [ ] **Step 5: Commit** `engine: decisions and account drawdown`

### Task 7: Core metrics

**Files:** Create `metrics.py`. Test `tests/test_metrics.py`.

**Interfaces:**
- Consumes: `list[Decision]`, `r_per_contract: Decimal`, `r_source`
- Produces: `core_metrics(ds: list[Decision], r_usd: Decimal) -> CoreMetrics`, with fields:
  - counts: `n, n_wins, n_losses, n_scratches`
  - non-scratch: `win_rate, avg_win, avg_loss, median_win, median_loss, avg_win_pts, avg_loss_pts, rr_achieved, breakeven_wr`
  - all trades: `expectancy, expectancy_per_contract, profit_factor, net, gross, costs, cost_share_of_gross`
  - drawdown and pace: `max_drawdown, longest_losing_streak, trades_per_day, median_hold_s`
  - Every ratio is `Decimal | None`.

- [ ] **Step 1: Tests.** Use five decisions with nets +30, −10, −10, −10 and a scratch (gross 1.25, net −0.75), in that order:

```python
assert m.win_rate == D("0.25") and m.rr_achieved == D("3") and m.breakeven_wr == D("0.25")
assert m.net == D("-0.75") and m.expectancy == D("-0.15")
assert m.profit_factor.quantize(D("0.0001")) == D("0.9756")   # 30 / 30.75
assert m.max_drawdown == D("30.75") and m.longest_losing_streak == 3 and m.n_scratches == 1
def test_no_losses_ratios_none(): # Review Focus 2
    m = core_metrics([win(10), win(5)]); assert m.rr_achieved is None and m.breakeven_wr is None and m.profit_factor is None
def test_no_wins(): ...  # rr None, win_rate 0
def test_empty(): ...    # n == 0, all ratios None
```

- [ ] **Step 2–4:** fail, implement, pass. Scratches neither extend nor break a losing streak. Max drawdown is peak-to-trough of cumulative net, starting from 0.
- [ ] **Step 5: Commit** `engine: core metrics`

### Task 8: Segment cuts

**Files:** Create `segments.py`. Test `tests/test_segments.py`.

**Interfaces:**
- Consumes: `Decision`, `core_metrics`, `r_usd`
- Produces:
  - `Segment(cut: str, key: str, label: str, decision_ids: list[str], metrics: CoreMetrics)`
  - `build_segments(ds, r_usd) -> list[Segment]`
  - `SEGMENTERS: dict[str, Callable]` with cut ids:
    - `time`: 09:30–09:40, 09:40–09:50, 09:50–10:00, 10:00–10:10, 10:10–10:20 and 10:20–10:30, then 30-minute buckets to 16:00, plus `other`. Adjacent buckets with n < 20 merge left to right.
    - `nth`: 1, 2, 3+
    - `day_state`: `first`, `after_win`, `after_loss`, `day_down_1r`, `day_up`
    - `size`: by size value
    - `size_vs_prev`: `up_after_loss`, `same_after_loss`, `down_after_loss`, `other`. "After a loss" means the previous same-day decision lost.
    - `direction`
    - `root`
    - `weekday`
    - `hold`: under 1 min, 1–5 min, 5–15 min, over 15 min
    - `reentry`: entered 5 minutes or less after a losing exit
    - `added_to_loser`: a scale-in leg whose price was worse than the average entry at that point
    - `day_count`: days with 1, 2 or 3+ decisions; the key applies to every decision on that day

- [ ] **Step 1: Tests.** Hand-built decisions check each cutter's key assignment. Required:
  - `test_time_buckets_and_merge`: 25 decisions at 09:31 and 3 at 09:45 merge into `09:30–09:50`.
  - `test_up_after_loss_counts_only_same_day_followups`
  - `test_day_down_1r_uses_stated_r`: r = $25 and day net −30 before the entry give `day_down_1r`.
  - `test_added_to_loser`
  - `test_day_count_keys`
- [ ] **Step 2–4:** fail, implement, pass. **Step 5: Commit** `engine: segment cuts`

### Task 9: Chance baseline and confidence labels

**Files:** Create `stats.py`. Test `tests/test_stats.py`.

**Interfaces:**
- Consumes: `Segment`, `list[Decision]`
- Produces:
  - `chance_baseline(ds, k: int, draws: int = 2000, seed: int = 7) -> Baseline(p05, p50, p95)`: the net-P&L delta from removing k random decisions.
  - `halves_agree(seg, ds) -> bool`
  - `bootstrap_diff_ci(seg_nets, rest_nets, alpha: float, draws=4000, seed=7) -> tuple[Decimal, Decimal]`
  - `confidence(seg, ds, n_cuts_tested: int) -> Literal["strong","worth_testing","too_early"]` plus `trades_needed: int | None`

**Decided thresholds (§9.2, fixed for every trader):**
- `too_early`: n < 20, or the rest of the history has n < 20. `trades_needed` = 20 − n.
- `strong`: all of these hold:
  - n ≥ 40
  - the segment's removal delta is beyond the baseline's p95 (or p05 for a helpful segment)
  - `halves_agree`
  - the bootstrap CI of (segment mean net − rest mean net) excludes 0 at `alpha = 0.10 / n_cuts_tested` (Bonferroni)
- `worth_testing`: anything else that clears the baseline p90 or p10.
- Otherwise the segment isn't a finding.

- [ ] **Step 1: Tests**
  - `test_baseline_deterministic_with_seed`
  - `test_removing_worst_k_beats_baseline`: 200 decisions, segment = the 30 worst, so the delta exceeds p95.
  - `test_random_segment_not_strong`: a random 30-decision segment from N(0,10) nets with seed 1 isn't strong.
  - `test_thin_segment_too_early_with_needed`: n = 12 gives `("too_early", 8)`.
  - `test_halves_disagree_caps_at_worth_testing`
  - `test_more_cuts_tightens_alpha`: the same segment is strong with `n_cuts_tested=1` and not strong with `n_cuts_tested=200`.
- [ ] **Step 2–4:** fail, implement with numpy `default_rng(seed)`, pass. **Step 5: Commit** `engine: chance baseline and confidence`

### Task 10: Rule simulation with out-of-sample check

**Files:** Create `simulate.py`. Test `tests/test_simulate.py`.

**Interfaces:**
- Consumes: `Decision`, `core_metrics`, `confidence` inputs
- Produces:
  - `RuleSpec` (pydantic discriminated union): `CapPerDay(n)`, `DailyStop(r_multiple)`, `SkipWindow(start, end)`, `NoSizeUpAfterLoss()`, `Cooldown(minutes)`, `MaxSize(n)`. Task 24 reuses this same union for adopted rules.
  - `apply_rule(ds, rule, r_usd) -> list[Decision]  # kept/adjusted decisions`
  - `simulate_rules(ds, r_usd) -> list[SimResult(rule, net_before, net_after, delta, metrics_after, oos: OOSResult | None, confidence)]`
  - `OOSResult(chosen_on_first_half: RuleSpec, delta_second_half: Decimal, holds: bool)`

**Rule semantics (decided):**
- `CapPerDay(n)` keeps decisions with `n_in_day <= n`.
- `DailyStop(k)`: once the day's cumulative net is ≤ −k·R, no new decisions that day. The decision that crossed the line is kept.
- `SkipWindow` drops decisions whose entry falls in [start, end).
- `NoSizeUpAfterLoss` rescales a decision that sized up after a same-day loss down to the previous size. Net is scaled per contract, and the result is labeled `approximate=True`.
- `Cooldown(m)` drops decisions entered within m minutes of a losing exit.

Candidate grid:
- `CapPerDay` 1–3
- `DailyStop` 1R and 2R
- `SkipWindow` for every time segment with negative net
- `NoSizeUpAfterLoss`
- `Cooldown` 5, 10 and 15 minutes
- `MaxSize` 1

Out-of-sample: split at the median trading day. Pick the best parameter in each rule family on the first half and score it on the second half. `holds` = delta_second_half > 0.

- [ ] **Step 1: Tests**
  - `test_cap_2`: a day with nets +10, −5, −8 and a day with +6 give cap-2 delta +8.
  - `test_daily_stop_keeps_crossing_trade`: r = 10, a day with −6, −6, +20 gives a kept net of −12 and a delta of −20.
  - `test_skip_window`
  - `test_no_size_up_rescales`: a 1-lot loss of −10 followed by a 2-lot loss of −24 becomes −12, flagged approximate.
  - `test_cooldown`
  - `test_oos_flags_rule_that_only_helps_first_half`: a synthetic history where the cap helps only in the first half gives `holds is False` and confidence ≠ strong.
- [ ] **Step 2–4:** fail, implement, pass. **Step 5: Commit** `engine: rule simulation and out-of-sample check`

### Task 11: Target candidates

**Files:** Create `targets.py`. Test `tests/test_targets.py`.

**Interfaces:**
- Produces: `target_candidates(m: CoreMetrics, sims: list[SimResult]) -> list[TargetCandidate(metric_id, baseline: Decimal, target: Decimal, arithmetic: str, inputs: dict[str, str]  # field ids used)]`
- Rules:
  - Win rate: `ceil((breakeven_wr*100 + 1.5)) / 100`. With break-even 31.4%, the target is 33%.
  - Trades per day: the best strong or worth-testing `CapPerDay` n.
  - Expectancy: target win rate × avg_win − (1 − target win rate) × |avg_loss| − average scratch cost per trade.
  - Rule-break days: 0 for any adopted rule.
  - Omit any candidate whose inputs are `None`.

- [ ] **Step 1: Tests**
  - `test_winrate_target_matches_reference_style`: break-even 0.314 gives 0.33.
  - `test_expectancy_target_arithmetic`
  - `test_none_inputs_omitted`
- [ ] **Step 2–4:** fail, implement, pass. **Step 5: Commit** `engine: target candidates`

### Task 12: EngineResult, field registry and CLI

**Files:**
- Create `result.py`, `cli.py`
- Test: `tests/test_result.py`, `tests/test_cli.py`

**Interfaces:**
- Consumes: everything above
- Produces:
  - `analyze(fills, accounts: dict[str, AccountInfo], stated_stop_pts: dict[str, Decimal] | None, level_hint: str | None) -> EngineResult`
  - `EngineResult` sections: `meta`, `core`, `segments`, `findings`, `sims`, `targets`, `not_sure_yet`, `accounts`, `warnings`. `meta` holds n, date range, roots, `r_usd`, `r_source`, level and `n_cuts_tested`. `findings` are the segments that qualify, sorted by |dollar impact| × confidence weight (strong 1.0, worth testing 0.5).
  - `FieldRegistry.fields: dict[str, Field(value, kind: Literal["pct","usd","pts","count","ratio","time","date","text"])]`
  - Field id grammar: `core.win_rate`, `seg.time.0930-0940.net`, `seg.size.1.win_rate`, `find.2.impact`, `sim.cap_per_day.2.delta`, `target.win_rate.target`, `acct.ACC1.max_dd_eod`.
  - `level = "new"` when n < 30 decisions (§9.6).
  - CLI: `coach-engine analyze <csv...> --platform <name|mapped> --map map.json --tz <IANA> --commission <usd/side> --account-kind ACC=eval --stated-stop-pts 5 -o result.json`

- [ ] **Step 1: Tests**
  - `test_every_numeric_value_has_field_id`: walk the result, and every number appears in the registry.
  - `test_field_ids_stable_across_runs`
  - `test_new_level_under_30`
  - `test_cli_end_to_end_on_fixture`: the `mapped_basic` fixture gives JSON whose `core.n` equals the hand count.
  - `test_no_raw_fills_or_account_ids_in_llm_view`: `EngineResult.llm_view()` contains none of the fixture's account strings or fill IDs. Accounts are aliased `ACC1`, `ACC2`, ….
- [ ] **Step 2–4:** fail, implement, pass. **Step 5: Commit** `engine: EngineResult, field registry, CLI`

### Task 13: Golden test *(needs Task 4 and the export)*

**Files (all in gitignored `golden/`):**
- `golden/<export>.csv`
- `golden/handcheck.xlsx`: a hand worksheet with formulas from the raw fills
- `golden/expected.yaml`
- `golden/differences.md`
- Test: `engine/tests/test_golden.py`. It is skipped when `golden/` is absent, so CI never needs the data.

- [ ] **Step 1: Run the engine** on the export: `coach-engine analyze golden/<export>.csv --platform <p> --tz <tz> --stated-stop-pts 5 -o golden/result.json`
- [ ] **Step 2: Build the hand worksheet,** independently of engine code:
  - trades by flat-to-flat
  - n, wins, losses, scratches, win rate, avg win and avg loss, reward to risk, break-even, net
  - 1-lot vs 2-lot rows
  - one-trade vs 3+ trade days
  - the three reference windows
  - "losses followed by a same-day trade" and how many of those sized up
- [ ] **Step 3: Write `expected.yaml`** from the worksheet. Then write `test_golden_matches_handcheck` asserting every listed field exactly, to the cent and to 0.1 percentage point.
- [ ] **Step 4: Run** `uv run pytest tests/test_golden.py -v`. For any mismatch, find which side is wrong. A wrong worksheet gets corrected. A wrong engine is fixed with a new fixture test in the owning task.
- [ ] **Step 5: Write `golden/differences.md`:** one row per reference-plan figure (29.9%, 2.31:1, 31.4%, 71 of 102, +$749/−$1,510, $1,069/−$1,529, +$290/−$803/39% on 18, median loss 3.50 pt, 10.8% reached 3R, 8.25 pt median winner). Columns: reference | engine | cause (definition / data v1 doesn't read / engine bug fixed) | note.
- [ ] **Step 6: Founder review gate.** Post the worksheet summary and differences.md. Phase 2 starts once the founder confirms.

---

# Phase 2: Coach writer and checker

### Task 14: Report schema with field references

**Files:** Create `engine/src/coach_engine/coach/schema.py`. Test `tests/coach/test_schema.py`.

**Interfaces:**
- Produces: `DraftReport` (pydantic). It is also exported as JSON Schema for the model's tool input.
  - `headline: RefText`
  - `where_you_stand: list[FieldId]`
  - `findings: list[DraftFinding(finding_id, title: RefText, evidence: RefText, cost: FieldId, confidence_from: FieldId)]`, 3–5 items, or 1–3 for level new
  - `playbook: list[DraftRule(rule: RuleSpec, why: RefText, based_on: list[finding_id | sim_id])]`
  - `next_100: list[DraftTarget(target_id, why: RefText)]`
  - `not_sure_yet: list[DraftUnsure(segment_id, note: RefText)]`
- `RefText` is a string where numbers appear only as `{field.id}`.

- [ ] Tests:
  - `test_schema_rejects_six_findings`
  - `test_refs_extracted` (`"won {seg.size.1.win_rate} on {seg.size.1.n} trades"` gives 2 ids)
  - `test_json_schema_exports`

  Then implement and commit `coach: report schema`.

### Task 15: Resolver and formatter

**Files:** Create `coach/resolve.py`. Test `tests/coach/test_resolve.py`.

**Interfaces:**
- Produces:
  - `format_value(Field) -> str`
  - `resolve(draft: DraftReport, result: EngineResult) -> ResolvedReport`: the same shape with display strings, plus `footer = "Not investment advice."`

**Formats (decided):**
- pct: one decimal, e.g. `29.9%`
- usd: sign, $, commas, no cents at $100 or more, e.g. `−$1,510` and `+$290`
- pts: two decimals, e.g. `3.50 pt`
- ratio: e.g. `2.31:1`
- count: integer

Tests:
- `test_formats`: −1510.0 → `−$1,510`; 0.299 → `29.9%`; 2.3125 → `2.31:1`; 3.5 → `3.50 pt`
- `test_unknown_ref_raises`

Then implement and commit `coach: resolver and formatter`.

### Task 16: Checker

**Files:** Create `coach/checker.py` and `coach/banned_language.yaml` (a seed list; Task 27 replaces it). Test `tests/coach/test_checker.py`.

**Interfaces:**
- Produces: `check(draft: DraftReport, result: EngineResult) -> list[Violation(code, path, detail)]`
- Codes:
  - `unknown_ref`
  - `bare_digit`: a digit outside `{}`, except fixed labels such as "next 100 trades" or "1R"
  - `rule_on_too_early`: a playbook rule's `based_on` points at a too-early finding or sim
  - `banned_rule_kind`: any stop, target or setup rule; the RuleSpec union has no such types, so this catches free text that names them
  - `market_language`: buy/sell/long/short recommendations, price direction, instrument picks, from the regex list in the YAML
  - `finding_not_in_engine`
  - `target_not_in_candidates`

- [ ] Tests: one test per code with a minimal draft that triggers it, plus `test_clean_draft_passes` on a hand-written valid draft over the Task 12 fixture result. Then implement and commit `coach: checker`.

### Task 17: Writer with retry loop

**Files:** Create `coach/writer.py`, `coach/prompts/system.md`, `coach/prompts/voice_examples.md` (the 5 "why, from your record" lines from the 3R plan as style examples, with numbers replaced by refs). Test `tests/coach/test_writer.py`, with a fake client.

**Interfaces:**
- Produces: `write_report(result: EngineResult, context: TraderContext | None, previous: ResolvedReport | None, client=Anthropic(), model: str = env COACH_MODEL, max_retries: int = 2) -> ResolvedReport | HeldReport(violations, attempts)`
  - Calls the API with tool use (a single tool whose input schema is the `DraftReport` JSON Schema, forced via `tool_choice`).
  - Sends `result.llm_view()` only.
  - On violations it retries with the violation list appended.
  - After `max_retries` failures it returns `HeldReport` and logs it. Nothing unchecked is ever returned.

- [ ] Tests:
  - `test_retry_then_pass`: the fake returns a bare-digit draft, then a clean one, so 2 calls and a resolved report.
  - `test_held_after_three_failures`
  - `test_payload_has_no_raw_fills`

  Then implement and commit `coach: writer and retry loop`.

### Task 18: New-trader starter plan

**Files:** Create `coach/starter.py`. Test `tests/coach/test_starter.py`.

**Interfaces:**
- Produces: `starter_rules(stated_stop_pts) -> list[RuleSpec]`. Defaults: `MaxSize(1)`, `CapPerDay(2)`, `DailyStop(2)`. The trader states the stop; the engine never sets it.
- The level-new report has a "first 50 trades" goal and only strong findings. These defaults are a placeholder until Task 27.

- [ ] Tests:
  - `test_new_level_report_only_strong_findings`
  - `test_starter_rules_present`
  - `test_first_50_target_present`

  Implement, commit `coach: starter plan`.

### Task 19: Golden report and model choice

- [ ] **Step 1: Model comparison.** Run `coach-engine report golden/result.json` with `COACH_MODEL=claude-sonnet-5-5` and with `claude-opus-5-5`, 3 runs each. Record pass-on-first-try rate, cost and the founder's preference in `golden/model_choice.md`. Default to the cheaper model unless the founder prefers the other's report.
- [ ] **Step 2: Comparison worksheet.** Put the chosen report and the 3R plan side by side in `golden/report_vs_3r.md`. For each 3R behavior rule (size, 2 trades, window, sizing up after losses), note whether the Coach found it, with what confidence, and why if not.
- [ ] **Step 3: Founder acceptance gate.**

---

# Phase 3: Web app

Layout: `web/` (Next.js App Router, Drizzle, Clerk) and `worker/` (FastAPI wrapper around `coach_engine`, deployed on Render). Jobs go through a Postgres `jobs` table polled by the worker with `FOR UPDATE SKIP LOCKED`, so no extra queue service is needed.

### Task 20: Schema, auth, account profile

**Files:** `web/db/schema.ts`, `web/app/(app)/settings/accounts/*`, `web/lib/auth.ts`. Tests: `web/db/schema.test.ts` and e2e `web/e2e/profile.spec.ts`.

**Tables:**
- `traders(id, clerk_user_id, tz, stated_stop_pts, level)`
- `accounts(id, trader_id, external_name, kind, commission_per_side, drawdown_limit, drawdown_type)`
- `uploads(id, trader_id, platform, source_tz, status, warnings jsonb, created_at)`
- `fills(id, upload_id, account_id, payload_enc bytea, fingerprint, fill_id)`
- `reports(id, trader_id, kind: 'initial'|'cycle', engine_result_enc, report_json, status, created_at)`
- `plans(id, trader_id, cycle_no, rules jsonb, targets jsonb, adopted_at)`
- `jobs(id, kind, payload, status, attempts, error)`
- `share_links(id, report_id, token, revoked_at)`

Fills and engine results are encrypted with AES-256-GCM. The data key is wrapped by a KMS key held in a host secret.

- [ ] Tests:
  - `test_fill_payload_not_plaintext`
  - e2e: sign in, add two accounts (one eval with a $2,000 EOD limit), and the settings persist

  Commit `web: schema, auth, accounts`.

### Task 21: Upload, preview, time-zone confirm

**Files:** `web/app/(app)/upload/*`, `worker/app.py` (`POST /preview`, `POST /analyze`). Tests: `worker/tests/test_api.py` and e2e `web/e2e/upload.spec.ts`.

- Preview shows fills → trades, date range, roots, unreadable rows and open positions. It has a source-time-zone select prefilled from `Parser.default_tz` and shows the cluster warning.
- For an unknown format, the column-mapper screen saves a `ColumnMap` per trader.

- [ ] Tests:
  - the preview numbers match the engine CLI on the fixture
  - changing the time zone to CT re-previews and clears the warning
  - an unknown CSV goes to the mapper, and saving the mapping gives a preview

  Commit `web: upload and preview`.

### Task 22: Job pipeline and report page

**Files:** `worker/jobs.py`, `web/app/(app)/reports/[id]/page.tsx`. Tests: `worker/tests/test_jobs.py` and e2e `web/e2e/report.spec.ts`.

- The pipeline is a job: dedupe/merge, then `analyze`, then `write_report`, then store.
- The page renders `ResolvedReport` in the §8.4 order:
  - headline
  - where you stand
  - findings with confidence chips
  - playbook with "adopt" checkboxes
  - next-100 table
  - not sure yet
  - footer
- A held report shows "Your report needs a manual check; we'll email you."

- [ ] Tests:
  - the e2e fixture upload gives a report in under 5 minutes (§11), with the API mocked in CI and live in a nightly job
  - a held report never renders numbers

  Commit `web: pipeline and report page`.

### Task 23: PDF, share link, delete all data

**Files:** `web/app/api/reports/[id]/pdf/route.ts` (Playwright print), `web/app/s/[token]/page.tsx`, `web/app/(app)/settings/delete/*`.

- [ ] Tests:
  - the PDF contains the headline and the footer
  - a revoked token returns 404
  - delete-all removes every row for the trader across all tables (checked by a count query) and the Clerk user

  Commit `web: pdf, share, delete`.

---

# Phase 4: Tracking and cycles

### Task 24: Adopted plan storage

Adopting rules on the report writes `plans(rules: RuleSpec[], targets)`, reusing the Task 10 union. The cycle starts at the first decision after `adopted_at`.

- Test: adopting 2 of 4 rules stores exactly those 2, and a re-adopt starts a new cycle only after confirmation.
- Commit `tracking: plan storage`.

### Task 25: Adherence and progress in the engine

**Files:** `engine/src/coach_engine/tracking.py`. Test `tests/test_tracking.py`.

**Interfaces:**
- Produces: `track(ds, plan) -> Tracking(per_rule: list[RuleAdherence(rule, days_kept, days_total, net_kept, net_broken)], per_target: list[TargetProgress(metric_id, value, n_so_far, of=100, status: 'on_track'|'behind'|'too_early')])`, with field ids `track.rule.<i>.*` and `track.target.<id>.*`.
- A rule is checked per day for day rules (cap, stop, window) and per decision for decision rules (size, cooldown).

- [ ] Tests:
  - `test_cap_adherence`: 21 days, 3 over the cap, gives `18 of 21`, and net on broken days is the hand sum
  - `test_target_too_early_under_20`
  - `test_status_on_track`

  Commit `tracking: adherence and progress`.

### Task 26: Progress UI and cycle review

- The dashboard shows progress and adherence after each upload.
- When decisions since `adopted_at` reach 100, a `cycle_review` job runs analyze → writer (with `previous` set and the cycle's tracking added to the result) → checker.
- Writer prompt addition: what improved, whether each change is beyond noise (bootstrap CI on before vs after, the same alpha rule as Task 9), what to keep or drop, and the next plan.
- Tests:
  - an e2e replay uploads the first 120 golden-like synthetic decisions in two uploads
  - the cycle review appears once, and every number in it resolves

  Commit `tracking: cycle review`.

---

# Phase 5: Billing and launch

### Task 27: Legal copy *(depends on the lawyer)*

- Replace `banned_language.yaml`, the footer text and the starter defaults with the lawyer-approved versions.
- Test: the checker suite passes, and new cases are added for each phrase the lawyer flags.
- Commit `legal: approved framing`.

### Task 28: Stripe subscriptions

- Stripe Checkout plus a webhook (`/api/stripe/webhook`) sets `traders.plan_status`. Uploads beyond the free preview need an active subscription. The price is a config value, since pricing is undecided.
- Tests use the Stripe CLI fixtures: `checkout.session.completed` activates, and `customer.subscription.deleted` deactivates.
- Commit `billing: stripe`.

### Task 29: Remaining parsers

Repeat Task 4 for each remaining platform (Tradovate, NinjaTrader, Rithmic R | Trader Pro) as soon as a real anonymized sample exists. Each one gets the same four tests.

### Task 29b: True R from order history (§6)

- Optional order-history upload. Match each trade's protective stop order (same account and root, opposite side, a stop type, placed while the position was open) to compute planned risk.
- Trades with a matched stop get `r_true`. Segment and target R figures use `r_source: "order_stop"` where at least 80% of trades in scope matched; otherwise they keep the existing source.
- Tests: matched, unmatched and a moved stop (the last stop price before exit counts).

### Task 30: Launch checklist

- Privacy policy states that only summaries go to the Anthropic API.
- Encryption key rotation is tested.
- Nightly live-API e2e is green for 7 days.
- Held-report rate is under 5% across beta uploads.
- Delete-all is verified in production.
