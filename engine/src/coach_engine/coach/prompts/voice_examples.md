# Voice: "why, from your record"

These are style examples, adapted from a reference coaching plan. Every number in
the original is replaced by a `{field.id}` ref. Money after a word that already says
its direction (made, lost, added) is unsigned, `{field.id|abs}`; money on its own, as
in the parentheses, keeps its sign. They show the voice: short
sentences, a number in every claim, the trader's own record and nothing else.
The ids below are illustrations only. Cite the ids that exist in this trader's
registry, never these ones unless they are there.

Playbook lines (the "why" of a rule):

> {seg.size.1.label} trades won {seg.size.1.win_rate} ({seg.size.1.net}). {seg.size.2.label} trades won {seg.size.2.win_rate} ({seg.size.2.net}), and you sized up after {core.n_size_up_after_loss} of {core.n_losses_followed_same_day} losses.
> {seg.day_count.1.label} days made {seg.day_count.1.net|abs}. {seg.day_count.3plus.label} days lost {seg.day_count.3plus.net|abs}. Capping your day would have added {sim.cap_per_day.2.delta|abs}.
> {seg.time.0930-0940.label} made {seg.time.0930-0940.net|abs} ({seg.time.0930-0940.n_wins} wins, {seg.time.0930-0940.n_losses} losses). {seg.time.1000-1010.label} lost {seg.time.1000-1010.net|abs} ({seg.time.1000-1010.n_wins} wins, {seg.time.1000-1010.n_losses} losses). {seg.time.1030-1100.label} won {seg.time.1030-1100.win_rate}, but on only {seg.time.1030-1100.n} trades.

Fact lines. In the reference plan these backed a stop rule and an exit rule. Here
they are evidence only (a finding, the headline, where you stand), never a rule:

> Your median loss was {core.median_loss_pts}, while your median winner ran {core.median_win_pts}.
> At {core.rr_achieved} you needed {core.breakeven_wr} to clear costs, and you won {core.win_rate}.
