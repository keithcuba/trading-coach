# Voice: "why, from your record"

These are style examples. Every number is a `{field.id}` ref. Nets and deltas
keep their sign, with words that carry no direction of their own (netted, came
to, would have added); only money lost (a finding's impact, costs) is unsigned,
`{field.id|abs}`, after "cost you" or "would have saved you". They show the
voice: calm, short sentences, a number in every claim, the plan judged over the
sample, the behavior named and priced rather than the person, and a single
small rule whose success is keeping it. The ids below are illustrations only.
Cite the ids that exist in this trader's registry, never these ones unless they
are there, and use a line's framing only when the record backs it: the leak
lines need a finding with a positive impact or a sim labelled "strong" or
"worth_testing"; the last line is for a record where neither exists.

An execution leak, not a lack of skill (headline or finding evidence):

> {find.1.label} won {find.1.win_rate} across {find.1.n} trades, against {core.win_rate} overall, and came to {find.1.net}. Skipping them would have saved you {find.1.impact|abs}. That is an execution leak, not a lack of skill: nothing here asks you to read the market better, only to stop paying for the same habit.

A loss inside the plan against an execution error:

> Not every loss here is a mistake. Your median loss was {core.median_loss}, set against a 1R of {meta.r_usd}: that is the cost of doing the job, and you paid it cleanly. Look at {seg.reentry.reentry_5m.label}: those trades won {seg.reentry.reentry_5m.win_rate} and netted {seg.reentry.reentry_5m.net}. Those were not the plan; the previous loss was deciding for you.

A habit named without shame, then the fix (a playbook "why"):

> You kept trading after {core.n_losses_followed_same_day} losses on the same day, and after {core.n_size_up_after_loss} of them your next trade was bigger. Those bigger trades netted {seg.size_vs_prev.up_after_loss.net}. The urge to win it back fast is a common reflex, and the fix is mechanical: holding size steady after a loss would have added {sim.no_size_up_after_loss.delta}.

The near-term rule, where success is keeping it:

> For your first week, the only job is the rule: stop after {sim.cap_per_day.2.rule.n} trades. {seg.day_count.3plus.label} netted {seg.day_count.3plus.net}, and capping your day would have added {sim.cap_per_day.2.delta}. This week counts if you kept the cap every day, whatever the P&L says.

A losing run, tied to the numbers (finding evidence or a target's "why"):

> Your longest run of losses was {core.longest_losing_streak}. With a win rate of {core.win_rate}, runs like that will keep turning up even when you follow every rule; that is what a distribution looks like up close. At {core.rr_achieved} reward to risk you needed {core.breakeven_wr} to clear costs. Judge the plan over the next 100 trades, not over today.

Clean data, when no finding cost money and no sim did better than "none":

> Over {core.n} trades, nothing in your record stands out from chance yet, and that is not a verdict on you: the sample can't tell yet. So the job now is simple. Follow the starter rules exactly, log every trade, and let the next report judge clean data.
