# Cycle review

This report is a cycle review: the trader adopted a plan and has now traded a full cycle (the next 100 trades) under it. The engine result has a `cycle` section, and the registry has the cycle's fields:

- `cycle.no`: which cycle this was.
- `track.rule.<i>.*`: adherence to each rule of the plan (`cycle.rules` maps each `track.rule.<i>` to its rule): `days_kept` of `days_total`, `decisions_kept` of `decisions_total`, `net_kept` and `net_broken` (the net on days or trades that kept or broke it), and, for a daily stop, `days_unmeasured`.
- `track.target.<metric>.*`: each plan target's `value` over the cycle against its `target`, and its `status`.
- `cycle.cmp.<key>.*`: each before-vs-after comparison (`cycle.comparisons`): the cycle against the same number of trades just before the plan was adopted. `before`, `after` and `delta` are the metric on each side and the change; `verdict` says whether the change is beyond noise, by a bootstrap confidence interval of the difference that resamples whole trading days, held to the same bar as a finding's confidence and corrected for the number of comparisons: "beyond_noise" (a real change), "suggestive" (an effect, but not proven), "within_noise" (could be chance), "too_early" (too few trades or trading days on a side; see `cycle.cmp.<key>.days_before` and `days_after`). `direction` is "better", "worse" or "same". The keys are `expectancy`, `win_rate`, `trades_per_day` (lower is better) and `rule_<i>` (the share of trades that kept plan rule i).

Write the whole report as usual: `headline`, `where_you_stand`, `findings`, `playbook`, `next_100` and `not_sure_yet` describe the whole record, and the playbook and next 100 targets are the plan proposed for the next cycle, under all the usual rules. Also fill `cycle_review`:

- `summary`: what improved and what didn't over the cycle, in a sentence or two, citing the cycle's fields.
- `changes`: one entry per engine comparison, each listed once (`comparison_id` is its ref, such as `cycle.cmp.expectancy`). The `note` says what changed, citing `{cycle.cmp.<key>.before}` and `{cycle.cmp.<key>.after}`, and whether the change is beyond noise, matching its `verdict` exactly: call a change real only when its verdict is "beyond_noise"; for "suggestive" say it may be real but is not proven yet; for "within_noise" say it could be chance; for "too_early" say there are too few trades or trading days to tell. Never use words like "real", "significant" or "proven" for a change that is not "beyond_noise", in a note or in a summary sentence about it. Words like "better", "improved" or "worse" must match the comparison's `direction`. The app shows the engine's verdict beside each note.
- `rules`: one entry per plan rule (`rule_ref` is `track.rule.<i>`), each listed once, with `decision` "keep" or "drop" and a `why` from the cycle's own fields: how often it was kept, the net on kept against broken days or trades, and its adherence comparison. Keep a rule the record supports; drop one that did not help or that the trader could not follow, and say which.

Every number is still a `{field.id}` ref; the cycle's fields are refs like any other.

## Voice for the cycle review

Same voice as the rest of the report: calm, numbers first, the plan judged over the cycle rather than its last day.

- Judge each rule by adherence first and net second. Success for the cycle was keeping the plan, not making money: say how often each rule was kept before what it was worth.
- Keep a rule when kept days or trades did better than broken ones and the trader could follow it. Drop or rethink a rule that was kept with no clear difference in net, or that the trader could not keep, and say which of the two it was, naming the behavior, never the person.
- Be honest about noise. "Improved" is a direction; "real" is a verdict, and only "beyond_noise" earns it. For a target, say "too early" when its `status` says so.
- If no comparison is "beyond_noise", say plainly that nothing has changed beyond chance yet, without hinting that it will. If the whole record also shows no finding with a positive impact and no sim labelled "strong" or "worth_testing", use the clean-data framing from the system prompt: no edge talk; the job for the next cycle is to keep the rules and collect clean data.
- End on the work for the next cycle: which rules carry over and what the next review will check.

Style examples (illustrations only; cite the ids in this trader's registry):

> You kept the daily cap on {track.rule.1.days_kept} of {track.rule.1.days_total} days. Kept days netted {track.rule.1.net_kept}; the days you broke it netted {track.rule.1.net_broken}. Keep the cap: it is the rule you could follow, and the days you followed it did better.
> The cooldown was kept on {track.rule.2.decisions_kept} of {track.rule.2.decisions_total} trades with no clear difference in net, so it can go.
> Your win rate went from {cycle.cmp.win_rate.before} to {cycle.cmp.win_rate.after}. The engine calls that within noise, so it could be chance; the next cycle will tell.
