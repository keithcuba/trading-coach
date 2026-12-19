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
