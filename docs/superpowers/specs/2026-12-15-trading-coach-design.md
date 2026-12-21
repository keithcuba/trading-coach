# Trading Coach: Design

Date: 2026-12-15
Status: approved 2026-12-15, with review fixes applied (see §13)
Working name: TBD (the product is referred to here as "the Coach")

## 1. Intent and why

Most traders who try to go professional fail for the same reasons. They don't know whether they have an edge, they size too big to survive the variance, and they break their own rules under pressure. Existing trade journals (Tradervue, Edgewonk, TraderSync, TradeZella) show traders their data. Some now add AI summaries (TradeZella markets Zella AI as an "AI trading coach"), so having AI is not the difference. The Coach's difference is that every number is computed and checked, every finding carries a confidence label based on sample size, and thin samples never become rules.

The Coach does what a good risk manager or trading coach does. It reads a trader's own fills, finds the few habits that cost the most, writes a personal playbook of rules backed by the trader's own numbers, and sets measurable targets for the next 100 trades. Then it tracks the trader against those targets and starts the next round.

The reference for the output quality is a real plan the founder got from their own 2026 MES record (232 trades). Every rule in it came with "why, from your record" evidence, for example:

- "1 MES: one-lot trades won 42% (+$749). Two-lot trades won 22% (−$1,510), and you sized up after 71 of 102 losses."
- "2 trades: one-trade days made $1,069. Days with 3 or more trades lost $1,529."
- "Window: 9:30–9:50 made +$290. 9:50–10:30 lost −$803. 10:30–11:00 won 39%, but on only 18 trades."
- A "next 100 trades" table: metric, baseline, target, why (win rate 29.9% → 33%+ because the cost-adjusted break-even is 31.4%, etc.).

The founder said the trade log, not the charts, is what showed them where their profitability was lacking. That is the core of v1.

## 2. Who it's for

- **Market:** futures day traders, retail and prop-firm (evaluation and funded accounts). Primarily CME index micros/minis (MES, ES, MNQ, NQ, MYM, YM, M2K, RTY), with common others (CL, MCL, GC, MGC).
- **Levels:** all levels.
  - **New traders** (under about 30 trades of history) get a starter plan with safe defaults and the goal of collecting clean data.
  - **Experienced traders** get the full diagnosis and deeper cuts.
- **Business:** sold as a subscription product. Built by the founder with Claude.

## 3. Goals

1. A trader uploads a fills export and within minutes receives a written report that reads like the reference plan. It contains a diagnosis, 3–5 findings with dollar costs, a playbook of rules, and a next-100-trades target table.
2. Every number in the report traces back to a computed value from the trader's own data.
3. Every finding states how sure the Coach is, based on sample size. Thin samples are named as thin and never become rules.
4. Later uploads extend the same history. The Coach shows progress against targets, measures adherence to each rule, and states what rule breaks cost.
5. After 100 trades (a "cycle"), the Coach writes a cycle review covering what improved and what didn't, and proposes the next cycle's plan.
6. The product is good enough that traders pay for it over the existing journals, because it tells them what to change, not just what happened.

## 4. Non-goals (v1)

- No broker connection and no order enforcement (lockouts, flattening). Possible later phase.
- No market data. No MAE/MFE (how far a trade went against or for the trader before exit), no "what price did after entry," no chart or order-flow reading. Possible later phase.
- No stop-size or profit-target rules built from simulation. Without price data the engine cannot know what a wider stop or a different target would have done. It may *report* exit facts from fills (e.g. "median loss 3.50 pt", "share of winners closed at 15 pt or more") and compare them with a stop the trader states, but it never simulates exits. No setup or entry-location rules either.
- No mobile app. A responsive web app is enough.
- No social features or leaderboards.
- No asset classes beyond futures.

## 5. Anti-goals (a failure even if it works)

- **Giving trade signals or market calls.** The Coach only talks about the trader's own behavior: when, how big, how often, and under what conditions they trade. It never says what to buy or sell or where the market is going. Every report carries a "not investment advice" line.
- **Turning noise into rules.** A rule built on 12 trades that looks impressive is worse than no rule.
- **An invented or miscounted number.** One wrong number destroys trust in the whole product.
- **A pretty dashboard with no plan.** If a trader finishes reading and doesn't know what to do differently tomorrow, the product failed.
- **Generic advice** ("manage your emotions," "cut losers early") that isn't tied to the trader's own numbers.

## 6. Constraints

- **Input is the trade log only:** fills exports from Tradovate, NinjaTrader and Rithmic (R | Trader Pro). Optional order-history export, where available, to recover planned stops.
- **Fills don't contain planned stops on winning trades,** so true R-multiples (profit ÷ planned risk) are not available from fills alone. Default metrics:
  - "reward to risk achieved" = average win ÷ average loss
  - points per contract
  - **1R:** the risk the trader sets themselves (founder, 2026-12-21): dollars per trade, the same at any size ($200 is 4 points on 1 ES, 2 points on 2), or a stop in points, converted to dollars per contract. Their target is a multiple of it (1R, 2R, 3R, ...) and the report says how often they reach it. Only when no risk is set, order stops or the median loss are the stand-in. Every R figure says which source it used.
  
  If an order history with stop orders is uploaded, the engine upgrades to true R for the trades where the stop can be matched, unless the trader set their own risk: then R stays theirs and the order stops are compared with it.
- **Costs matter.** Commissions and fees come from the file when present, otherwise from a per-account setting with a sensible default per contract. The break-even win rate is always computed after costs.
- **Trade data is sensitive financial data.** Store it encrypted, let users delete all their data, and never use one trader's data in another trader's report. Only the engine's structured summary goes to the Anthropic API, never raw fills or account numbers. The privacy policy says so.

## 7. Approaches considered

### 7a. Product shape

| Approach | Trade-off | Decision |
|---|---|---|
| Web app with live Tradovate API connection | No install; can watch accounts 24/7. But it can only flatten an order after it's sent, and third-party API access is gated (reported ~$25/mo per user, a funded live account and possibly partner approval) | Later |
| NinjaTrader add-on for enforcement | Reaches Rithmic and Tradovate users, can flatten and lock. But Windows only, works only while NT is open, the lock uses unsupported techniques, and it means a second (C#) codebase | Later |
| **Analytics and coaching web app on uploaded exports** | Fastest to ship, works with every broker and prop firm. Has to win on the quality of its feedback, since enforcement isn't there | **Chosen** by the founder, on the condition that it is clearly more sophisticated than competitors |

### 7b. How the coaching is produced

| Approach | Trade-off | Decision |
|---|---|---|
| Fixed rules and templates | Numbers always right and cheap to run. But reads like a form letter and only catches patterns written in advance | Rejected |
| AI reads the raw log and writes everything | Flexible and reads well. But it can miscount, invent numbers or overfit thin samples | Rejected |
| **Combined: a stats engine computes every number and scores candidate findings; the AI picks and writes; a checker rejects any number not produced by the engine** | Readable *and* trustworthy. More to build: the engine, the AI step and the checker | **Chosen** |

## 8. The product as a trader meets it

1. **Sign up, create an account profile.** Broker/platform, the accounts they trade (a prop trader may have several), each account's type (sim, prop evaluation, prop funded, live; sim is left out of analysis by default), commission per contract if their file doesn't include it, and time zone (default US Eastern).
2. **Upload.** Drag in one or more CSV exports. The app detects the format, shows a preview ("212 fills → 98 trades, Jan 3 – Mar 28, MES and MNQ"), and flags anything it couldn't read. The preview asks for the time zone the file's timestamps are in (several exports, NinjaTrader's among them, use the computer's local time, not ET), prefilled from the parser's default for that platform. It warns when the fills cluster about a whole hour away from the 9:30 ET open, which usually means the wrong time zone.
3. **Optional context (two or three questions, skippable).** The trader's intended setups or rules if they have them, intended stop size, and whether an account is a prop evaluation (with its drawdown limit). The Coach uses this to check intent against behavior. It never needs it.
4. **The report.** Laid out like the reference plan:
   - **Headline:** one sentence naming the single biggest thing holding the trader back, with its number.
   - **Where you stand:** win rate, average win/loss, reward-to-risk achieved, expectancy per trade and per contract, break-even win rate after costs, net P&L, max drawdown, trades per day.
   - **Findings (3–5):** each with the evidence from their record, what it cost in dollars, and a confidence label.
   - **Your playbook:** the rules that follow from the findings. Each rule has a "why, from your record" line.
   - **Next 100 trades:** target table (metric | baseline | target | why).
   - **What we're not sure about yet:** patterns that look interesting but have too few trades, with how many more trades are needed to decide.
   - A "not investment advice" footer.
5. **Keep uploading.** Each new export is merged with the history and duplicates are removed. The trader sees:
   - progress against each target (e.g. "win rate 31.8% over 44 of 100 trades, on track")
   - rule adherence (e.g. "kept the 2-trade cap on 18 of 21 days")
   - the cost of breaks (e.g. "days you broke the cap: −$412")
6. **Cycle review at 100 trades.** What changed and whether the change is real or within noise, what to keep, what to drop, and the plan for the next cycle.
7. **Export / share.** The report as a PDF or a shareable private link (for a mentor or accountability partner).

## 9. How it works

### 9.1 Import and trade reconstruction

- One parser per platform export format (Tradovate, NinjaTrader, Rithmic R | Trader Pro), plus a fallback column-mapping screen for unknown CSVs. Launch order (Claude's call): the founder's platform first, tested on their real exports, with the column mapper covering the rest. The other platforms' parsers ship as soon as real sample files are collected (from beta users or the founder's own accounts).
- Normalize fills to: account, instrument (root + expiry), side, quantity, price, timestamp (converted to US Eastern from the time zone confirmed at upload), commission/fees, and order ID if present.
- A contract-spec table (tick size, tick value, point value, exchange session times) for supported instruments.
- Rebuild trades from fills. **A trade is one position from flat back to flat** (Claude's call: that's how traders count trades and how daily caps are counted). FIFO-matched entry/exit legs are stored under each trade for detail, and to allocate P&L when a position has scale-ins or scale-outs. A reversal (long → short in one fill) closes one trade and opens the next. The size of a trade is its maximum open quantity.
- **Win/loss definitions** (Claude's call): a trade's result is net of commissions and fees. A trade is a **scratch** when |gross| ≤ its round-trip costs; this test comes first. Otherwise win = net > 0 and loss = net < 0. Scratches are counted and shown.
  - Win rate, average win, average loss, reward to risk achieved and break-even win rate all use the same non-scratch trades, so win rate and break-even can be compared directly. Win rate = wins ÷ (wins + losses). Reward to risk achieved = average net win ÷ |average net loss|. Break-even win rate = |average net loss| ÷ (average net win + |average net loss|).
  - Net P&L, expectancy and costs include every trade, scratches too, since scratches cost commissions. Expectancy = net P&L ÷ all trades.
  - Points per contract for a trade with scale-ins or scale-outs = gross points summed over its FIFO legs ÷ its maximum open quantity.
- Assign each trade to a trading day (the CME session date for overnight trades) and number it within the day.
- Dedupe across uploads by fill ID, or by a fingerprint of the fields when there is no ID.
- **Per-trader analysis, with copied trades collapsed** (founder's decision). The trader is the unit of analysis, of the plan and of the 100-trade cycle. Trades on different accounts with the same instrument root and direction, opened within a few seconds of each other, are grouped into one **decision**. All trader-level stats count decisions:
  - trade counts, the daily cap, re-entry detection and the cycle length use decisions
  - a decision's dollar result is its average per account, and its size is its per-account size
  
  The per-account view keeps every account's real P&L. Because a decision's result is averaged across accounts, the trader-level net P&L will not equal the sum of the account statements; the report says so wherever both appear. The grouping window and how to handle partial copies (a trade that reached only some accounts) are left to the builder.
- **Prop drawdown, per account.** End-of-day and realized-balance drawdown are computed exactly from fills. Intraday trailing drawdown (which follows peak *unrealized* equity) can't be, because fills don't show open P&L; it is shown as an estimate from realized balances, labeled "estimate, may understate," and never used in a rule.

### 9.2 Stats engine (deterministic, no AI)

Produces a single structured result that is the only source of numbers for the report.

**Core metrics:**
- win rate
- average and median win/loss (points per contract and dollars)
- reward to risk achieved
- expectancy
- break-even win rate after costs
- profit factor
- net and gross P&L
- costs as a share of gross
- max drawdown and longest losing streak
- trades per day
- holding time

**Cuts (segments), each with the core metrics:**
- time-of-day windows (default 10-minute buckets in the first hour, then 30-minute buckets, merged where samples are thin)
- trade number within the day (1st, 2nd, 3rd+)
- day state at entry (after a winning trade, after a losing trade, after the day is down ≥1R, after the day is up)
- position size, and size relative to the previous trade (e.g. sizing up after a loss). "After a loss" counts only losses followed by another trade the same trading day.
- added to a losing position (a scale-in while the open position was under water at the add price)
- long vs short
- instrument
- weekday
- holding time buckets
- quick re-entry (within N minutes of a loss, a proxy for revenge trading)
- days by number of trades (1, 2, 3+)

**Candidate findings.** For each segment that differs from the baseline, the engine records:
- the segment and its size (n)
- its metrics against the baseline
- the dollar impact (what the account would have made without those trades, or with them handled under a rule)
- a confidence label (below)
- a **chance baseline:** the dollar impact of removing the same number of randomly chosen trades (many draws). Removing losing trades after the fact always looks good, so a finding counts only when its impact clears this baseline.

**Rule simulation (what-if).** The engine replays the history under candidate rules and reports the result after costs:
- trade cap per day
- daily stop at −1R / −2R
- skip a time window
- fixed size / never size up after a loss
- cooldown after a loss

Each rule is also tested **out of sample:** its parameter (e.g. the cap of 2, the skipped window) is chosen on the earlier half of the history and scored on the later half. A rule that only helps in the half it was chosen on is never "strong."

**Confidence.** Each finding and rule gets one of three labels, from the sample size and how stable the effect is:
- **Strong:** enough trades, the effect points the same way in both halves of the history (earlier vs later), it clears the chance baseline, and for rules it holds out of sample.
- **Worth testing:** an effect is there but the sample is modest or the halves disagree.
- **Too early to say:** below the minimum sample. These never become rules. They appear only in "What we're not sure about yet," with the number of trades still needed.

The exact thresholds and statistical method (e.g. bootstrap intervals, minimum n) are left to the builder. They must be conservative, the same for every trader, and account for the number of cuts tested (more cuts means more that look good by chance).

**Target candidates.** For the next-100 table, the engine computes realistic targets, each with the arithmetic behind it. Examples: the win rate needed to clear break-even plus a margin at the target reward-to-risk; a trades-per-day ceiling implied by the trade cap; expectancy implied by the target win rate and reward-to-risk.

### 9.3 Coach (AI writing step)

- **Input:** the engine's structured result, the trader's optional context (stated rules, prop limits), the trader's level (new vs experienced) and, on later reports, the previous plan and progress.
- **Job:**
  - pick the 3–5 findings that matter most (by dollar impact and confidence, not novelty)
  - write the headline, findings, playbook rules with "why, from your record" lines, and the next-100 table (chosen from the engine's target candidates)
  - write the "not sure yet" section
- **Framing** (Claude's call): rules are presented as what the trader's own record supports, and the trader chooses which ones to adopt. Adopted rules become the plan that gets tracked. The Coach never tells anyone to trade, or to trade a given market or direction. Before launch, the founder should have a lawyer confirm that this framing, and the starter defaults for new traders, stay clear of regulated advice (e.g. CFTC commodity trading advisor rules). The checker's banned-language list follows that review, so the review starts at the beginning of the build, not just before launch.
- **Voice:** direct and specific, like the reference plan. Short sentences, numbers in every claim, no generic trading advice, no market calls.
- **Output is structured** (sections and fields, not free text) so the app renders it consistently and the checker can verify it.
- **The AI writes no numbers.** Wherever a number goes, it writes a reference to an engine field, e.g. `{seg.size_1.win_rate}`, and the app fills in the formatted value. This is what makes "zero unverified numbers" true by construction: a value-matching check can't tell a correct number attached to the wrong claim.
- **Model:** a current Claude model through the Anthropic API. Which model is the builder's call, based on quality vs cost testing.

### 9.4 Number checker

- Every field reference in the AI's output must resolve to a value in the engine result. Any digit written outside a reference (other than in fixed labels such as "next 100 trades") makes the output fail.
- Any reference that can't be resolved makes the output fail. The writing step is retried with the failures listed. After a set number of failed retries, the report is held and the problem logged. It is never shown unchecked.
- The checker also rejects:
  - a rule built on a "too early to say" finding
  - a stop-size, target or setup rule (out of v1, §4)
  - language that reads as a market call or trade signal

### 9.5 Tracking and cycles

- A plan belongs to the trader, not to an account, and is checked against their decisions (§9.1).
- A plan is stored with its rules in a form the engine can check against fills. Examples: max trades per day, a daily stop in dollars or R, allowed time windows, max size, never size up after a loss, cooldown minutes.
- On each upload the engine computes, for the current cycle:
  - progress toward each target
  - adherence to each rule, and P&L on rule-following vs rule-breaking days/trades
- At 100 trades (cycle length adjustable later), the cycle review runs through the same engine → coach → checker pipeline.

### 9.6 Levels

- **New traders (under about 30 trades):**
  - starter playbook with safe defaults: 1 micro contract, a 2–3 trade daily cap, a daily stop, a fixed stop size they choose
  - a "first 50 trades" goal focused on following the rules and collecting clean data
  - only "strong" findings, which will be rare at this size
- **Experienced traders:** the full report, with all cuts, rule simulations and cycle reviews.

## 10. Tech stack (Claude's call)

- **Web app:** TypeScript, Next.js, Postgres. Hosted on a mainstream platform.
- **Stats engine:** Python (pandas/numpy), run as a separate service or job. Good fit for the statistics and easy to test against hand-computed fixtures.
- **AI:** Anthropic API.
- **Auth and billing:** an off-the-shelf auth provider and Stripe subscriptions. Pricing is undecided and doesn't affect v1's build.
- **Testing:**
  - **Golden fixture:** the founder's own fills export. The reference plan's figures (29.9% win rate, 2.31:1, 31.4% break-even, "71 of 102 losses") weren't produced under the definitions in §9.1, so they aren't expected to match exactly. ("102 losses" is likely the losses followed by another trade the same day, not all losses: the plan's window line alone adds up to about 151 losses.) The test: recompute from the fills under §9.1's definitions, check the results by hand, and write down each difference from the reference plan with its cause, one of: (a) a different definition, (b) data v1 doesn't read (charts, footprint, price after entry), or (c) an engine bug, which gets fixed. The engine must match the hand-checked figures exactly. The reference plan stays the bar for the *style and usefulness* of the report's behavior findings (size, trade count, time window, sizing up after losses), not for its exact numbers, and not for its chart-based content.
  - Hand-built fixtures for partial fills, reversals, overnight sessions and duplicate uploads.

## 11. What success looks like

- **Golden test:** the engine matches the hand-checked figures from the founder's own fills exactly, every difference from the reference plan is written down with its cause, and the Coach's report holds up next to the reference plan's behavior findings.
- **Time:** a new user goes from upload to report in under 5 minutes.
- **Trust:** zero unverified numbers ever reach a user.
- **Real use:** traders come back to upload again, and rule adherence measurably rises across a cycle.

## 12. Left to the builder

- Visual and UI design of the report and app, within the layout in §8.4.
- Exact statistical method and thresholds for the confidence labels (§9.2), as long as they're conservative and uniform.
- Parser details for each export format, and the fallback column-mapper.
- Model choice and prompt design for the writing step. Retry limits for the checker.
- Hosting, job queue, storage encryption approach.
- Default commission values per platform.

## 13. Review changes (2026-12-15)

Applied after the design review, approved by the founder:
1. §11 golden test matches hand-checked figures, not the reference plan's numbers (agrees with §10).
2. Stop-size, target and setup rules are out of v1 (§4); golden-test differences are sorted by cause (§10).
3. Chance baseline for segment impact and out-of-sample checks for rules (§9.2).
4. The AI writes field references, not numbers (§9.3, §9.4).
5. Source time zone confirmed at upload (§8.2, §9.1).
6. Scratch handling and shared denominators (§9.1).
7. "After a loss" means a loss followed by a same-day trade (§9.2, §10).
8. Intraday trailing drawdown is an estimate (§9.1).
9. A stated stop defines 1R; median loss is the fallback (§6).
10. Cut for adding to losers, account types with sim left out by default, per-trader vs account P&L note, only summaries sent to the API, lawyer review at the start (§6, §8.1, §9.1, §9.2, §9.3).
