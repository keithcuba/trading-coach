# Voice: "why, from your record"

These are style examples. Every number is a `{field.id}` ref: nets and deltas
signed with words that carry no direction (netted, came to, would have added),
money lost `{field.id|abs}` after "cost you" or "would have saved you". The ids
are illustrations: cite only ids in this trader's registry. Use a line's framing
only when the record backs it: the leak line needs evidence (a finding with a
positive impact, or a finding or sim labelled "strong" or "worth_testing"); the
"paid it cleanly" line needs a median loss within 1R and `meta.r_source` other
than "median_loss"; the final lines are for a record with no evidence, each
for its own case. The hold-time line is for a finding whose `cut` is "hold".

An execution leak, not a lack of skill (headline or finding evidence):

> {find.1.label} won {find.1.win_rate} across {find.1.n} trades, against {core.win_rate} overall, and came to {find.1.net}. Skipping them would have saved you {find.1.impact|abs}. That is an execution leak, not a lack of skill: nothing here asks you to read the market better, only to stop paying for the same habit.

A hold-time finding, read as an exit problem:

> {find.2.label} came to {find.2.net} over {find.2.n} trades and cost you {find.2.impact|abs}. Trades that short usually mean an exit made by hand before your stop or your target, or a stop or target that ordinary noise reaches. Let your stop or your target end each trade; the hold time follows.

A loss inside the plan against an execution error:

> Not every loss here is a mistake. Your median loss was {core.median_loss}, set against a 1R of {meta.r_usd}: that is the cost of doing the job, and you paid it cleanly. Look at {seg.reentry.reentry_5m.label}: those trades won {seg.reentry.reentry_5m.win_rate} and netted {seg.reentry.reentry_5m.net}. Those were not the plan; the previous loss was deciding for you.

A habit named without shame, then the fix (a playbook "why"):

> You kept trading after {core.n_losses_followed_same_day} losses on the same day, and after {core.n_size_up_after_loss} of them your next trade was bigger. Those bigger trades netted {seg.size_vs_prev.up_after_loss.net}. The urge to win it back fast is a common reflex, and the fix is mechanical: holding size steady after a loss would have added {sim.no_size_up_after_loss.delta}.

The near-term rule, where success is keeping it:

> For your first week, the only job is the rule: stop after {sim.cap_per_day.2.rule.n} trades. {seg.day_count.3plus.label} netted {seg.day_count.3plus.net}, and capping your day would have added {sim.cap_per_day.2.delta}. This week counts if you kept the cap every day, whatever the P&L says.

A losing run, tied to the numbers (finding evidence or a target's "why"):

> Your longest run of losses was {core.longest_losing_streak}. With a win rate of {core.win_rate}, runs like that will keep turning up even when you follow every rule. Judge the plan over the next 100 trades, not over today.

Clean data, no evidence, and the engine lists `starter` rules (level new only):

> Over {core.n} trades, nothing in your record stands out from chance yet, and that is not a verdict on you: the sample can't tell yet. The job now: follow the starter rules exactly, log every trade, and let the next report judge clean data.

Clean data, no evidence, and `starter` is empty (no rules to cite):

> Over {core.n} trades, nothing in your record stands out from chance yet, and that is not a verdict on you. The job now is consistency: trade your usual plan the same way each session and log every trade, so the next report has clean data to judge.
