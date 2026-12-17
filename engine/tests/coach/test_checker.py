"""Checker (§9.4): every rule the draft can break, one minimal draft per code."""

import pytest
from pydantic import ValidationError

from coach_engine.coach.checker import Violation, check
from coach_engine.coach.schema import DraftReport
from coach_engine.result import EngineResult, analyze
from test_result import ACCT, COPY, infos, make_fills, pattern_days  # the Task 12 fixture


@pytest.fixture(scope="module")
def big() -> EngineResult:
    # find.1 seg.nth.3plus worse (strong), find.2 seg.time.1030-1100 worse (strong),
    # find.3 seg.time.0930-0940 better (impact < 0); unsure.1 too_early;
    # sim.cap_per_day.1 and sim.skip_window.1030-1100 strong, sim.cap_per_day.2 none.
    return analyze(make_fills(pattern_days(), accounts=(ACCT, COPY)), infos(ACCT, COPY))


def _clean() -> dict:
    return {
        "headline": "Your third trade of the day and later cost you {find.1.impact|abs}; "
                    "overall your net is {core.net}.",
        "where_you_stand": ["core.net", "core.win_rate", "core.rr_achieved", "core.breakeven_wr"],
        "findings": [
            {
                "finding_id": "find.1",
                "title": "Trades after your second of the day",
                "evidence": "{find.1.n} of them won {find.1.win_rate} against {core.win_rate} overall, "
                            "and they fed a long losing streak of {core.longest_losing_streak}.",
                "cost": "find.1.impact",
                "confidence_from": "find.1.confidence",
            },
            {
                "finding_id": "find.2",
                "title": "The {find.2.label} window",
                "evidence": "It netted {find.2.net} over {find.2.n} trades; a short hold time is not the "
                            "issue, your short trades and long trades both lost there.",
                "cost": "find.2.impact",
                "confidence_from": "find.2.confidence",
            },
        ],
        "playbook": [
            {
                "rule": {"kind": "cap_per_day", "n": 1},
                "why": "Stopping after your first trade would have added {sim.cap_per_day.1.delta}, "
                       "and it held in the later half of your history.",
                "based_on": ["find.1", "sim.cap_per_day.1"],
            },
            {
                "rule": {"kind": "skip_window", "start": "10:30:00", "end": "11:00:00"},
                "why": "Sitting out {find.2.label} would have added {sim.skip_window.1030-1100.delta}; "
                       "keep your daily stop at 1R as stated.",
                "based_on": ["find.2", "sim.skip_window.1030-1100"],
            },
        ],
        "next_100": [
            {"target_id": "target.win_rate",
             "why": "Over the next 100 trades, aim for {target.win_rate.target} against "
                    "{target.win_rate.baseline} now; the record supports it."},
        ],
        "not_sure_yet": [
            {"segment_id": "unsure.1",
             "note": "{unsure.1.label}: need {unsure.1.confidence.trades_needed} more trades."},
        ],
    }


def _draft(**over) -> DraftReport:
    return DraftReport.model_validate(_clean() | over)


def _with(section: str, i: int, **fields) -> DraftReport:
    d = _clean()
    d[section][i] = d[section][i] | fields
    return DraftReport.model_validate(d)


def codes(vs: list[Violation]) -> list[tuple[str, str]]:
    return [(v.code, v.path) for v in vs]


# --- the brief's tests -------------------------------------------------------

def test_clean_draft_passes(big):
    assert check(_draft(), big) == []


def test_unknown_ref(big):
    vs = check(_draft(headline="You made {core.nope} and {core.net}."), big)
    assert codes(vs) == [("unknown_ref", "headline")]
    assert "core.nope" in vs[0].detail


def test_numeric_ref_is_unknown_ref_not_bare_digit(big):
    # Task 14 review M2: {5.0} is ref-shaped but no field id
    vs = check(_draft(headline="You made {5.0} after {core.net}."), big)
    assert codes(vs) == [("unknown_ref", "headline")]
    assert "5.0" in vs[0].detail


def test_unknown_ref_in_every_ref_slot(big):
    d = _clean()
    d["where_you_stand"] = ["core.net", "core.gone"]
    d["findings"][0] |= {"cost": "find.1.nope", "confidence_from": "find.1.nothing"}
    d["playbook"][0]["based_on"] = ["find.1", "sim.cap_per_day.9"]
    d["next_100"][0]["why"] = "Aim for {target.win_rate.goal}."
    d["not_sure_yet"][0]["note"] = "Need {unsure.1.more}."
    assert codes(check(DraftReport.model_validate(d), big)) == [
        ("unknown_ref", "where_you_stand[1]"),
        ("unknown_ref", "findings[0].cost"),
        ("unknown_ref", "findings[0].confidence_from"),
        ("unknown_ref", "playbook[0].based_on[1]"),
        ("rule_sim_not_cited", "playbook[0].based_on"),
        ("unknown_ref", "next_100[0].why"),
        ("unknown_ref", "not_sure_yet[0].note"),
    ]


def test_bare_digit(big):
    vs = check(_draft(headline="You lost 803 dollars after {core.net}."), big)
    assert codes(vs) == [("bare_digit", "headline")]
    assert "'803'" in vs[0].detail


@pytest.mark.parametrize("text,bad", [
    ("Your 3rd trade netted {find.1.net}.", ["3rd"]),
    ("From 9:30 to 9:40 your net was {core.net}.", ["9:30", "9:40"]),
    ("Keep the daily stop at 2R.", ["2R"]),
    ("You won 29.9% of the time.", ["29.9%"]),
    ("Over the next 50 trades, hold {core.win_rate}.", ["50"]),
    # spelled-out numbers are invented numbers too
    ("Your last three trades netted {core.net}.", ["three"]),
    ("Half your trades came after a loss.", ["Half"]),
    ("You double your size after a loss.", ["double"]),
    ("Twenty trades, a hundred dollars.", ["Twenty", "hundred"]),
    # review I1: "one" and numerals that are not decimal digits
    ("Stop after one loss and cap it at one trade.", ["one"]),  # same text: one violation
    ("\u00bd your size after a loss.", ["\u00bd"]),
    ("\u2162 trades a day.", ["\u2162"]),
    ("\u2082 trades a day.", ["\u2082"]),
    ("Use 2\u00b2 contracts.", ["2", "\u00b2"]),
    ("\u2464 trades a day.", ["\u2464"]),
])
def test_bare_digit_cases(big, text, bad):
    vs = check(_draft(headline=text), big)
    assert [v.code for v in vs] == ["bare_digit"] * len(bad)
    for v, word in zip(vs, bad, strict=True):
        assert f"'{word}'" in v.detail


@pytest.mark.parametrize("text", [
    "Over the next 100 trades, hold {core.win_rate}.",
    "Next 100 Trades: hold {core.win_rate}.",
    "A daily stop at 1R would have cut {core.net}.",
    "It held in the first half and the second half of your history.",
    "You kept doubling down on losers.",
    "Your third trade and your first trade differ.",  # ordinals are allowed (controller ruling)
    "Each one of them lost; the one you won was your first.",
    "Treat one another's losses the same.",
    "{seg.time.0930-0940.net} in the opening minutes.",
    # fix round 2: pronoun and idiom uses of "one"
    "This one cost you most.",
    "That one hurt.",
    "Which one matters?",
    "At one point your net was {core.net}.",
    "A one-off loss is not a pattern.",
    "Respect one's own limit.",
    "Review them one by one.",
    "Try a one-on-one review of {find.2.net}.",
    # fix round 3: "one" after this/that/which/the/each/any is exempt only before the end,
    # punctuation or an allowlisted verb
    "This one is the worst.",
    "That one costs the most.",
    "The one I mean is {find.2.net}.",
    "Each one hurts.",
    "Any one would do.",
    "This one, not that one.",
    "That one stood out; this one helped.",
    "One by one, they added up.",
    "It was a one-off.",
    # fix round 4: "no one" is exempt only before the end, punctuation or an allowlisted verb
    "One of your windows netted {find.2.net}; no one is perfect.",
    "No one is perfect.",
    "Someone, anyone, everyone: no one.",
    "No one, not even you, wins every trade.",
])
def test_fixed_labels_and_non_numbers_pass(big, text):
    assert check(_draft(headline=text), big) == []


@pytest.mark.parametrize("text,bad", [
    ("Pick one thing.", ["one"]),
    ("Stop after one loss.", ["one"]),
    ("Try one day a week.", ["one"]),
    # fix round 3: a pronoun label must not swallow a real count after it
    ("Do this one trade only.", ["one"]),
    ("Take that one more trade.", ["one"]),
    ("This one day a week, rest.", ["one"]),
    ("Skip this one loss.", ["one"]),
    ("Tell me which one trade hurt.", ["one"]),
    ("Stop after one day, not a week.", ["one"]),
    ("Limit it to one day, then stop.", ["one"]),
    ("No more than one day, per week.", ["one"]),
    ("Go one by one trade.", ["one"]),
    ("Review them one by one each morning.", ["one"]),
    ("Any one window can hurt.", ["one"]),
    ("The one that won was your first.", ["one"]),
    ("One day a week, rest.", ["One"]),
    ("One day per week is enough.", ["One"]),
    ("One day each week is enough.", ["One"]),
    ("One day of rest helps.", ["One"]),
    ("Rest. One day a week.", ["One"]),
    ("Do this one-trade drill.", ["one"]),
    # fix round 4 (controller ruling): "one day" never exempt; "no one" before a noun flags
    ("One day you will see it.", ["One"]),
    ("Your net was {core.net}. One day you will see it.", ["One"]),
    ("Which one was it? One day, you will know.", ["One"]),
    ("One day, the pattern showed up.", ["One"]),
    ("Rest. One day off per week.", ["One"]),
    ("One day only.", ["One"]),
    ("One day without trading helps.", ["One"]),
    ("Rest. One day max.", ["One"]),
    ("One day off.", ["One"]),
    ("One day weekly.", ["One"]),
    ("One day,off", ["One"]),
    ("One day rule applies.", ["One"]),
    ("No one window made it back.", ["one"]),
    ("Someone, anyone, everyone: no one trade decides it.", ["one"]),
    ("There was no one trade that saved it.", ["one"]),
    ("Take no one day off.", ["one"]),
    ("Accept no one loss lightly.", ["one"]),
])
def test_count_uses_of_one_still_flag(big, text, bad):
    vs = check(_draft(headline=text), big)
    assert [v.code for v in vs] == ["bare_digit"]
    assert f"'{bad[0]}'" in vs[0].detail


def test_fixed_label_matches_whole_phrase_only(big):
    vs = check(_draft(headline="Over the next 1000 trades or 11R."), big)
    assert [v.detail.split("'")[1] for v in vs] == ["1000", "11R"]


def test_rule_on_too_early(big):
    # sims in the fixture are strong or none; mark the cited one too early
    early = big.model_copy(deep=True)
    for s in early.sims:
        if s.ref == "sim.cap_per_day.1":
            s.confidence.label = "too_early"
    vs = check(_draft(), early)
    assert codes(vs) == [("rule_on_too_early", "playbook[0].based_on[1]")]
    assert "sim.cap_per_day.1" in vs[0].detail


def test_rule_on_too_early_finding(big):
    early = big.model_copy(deep=True)
    early.findings[0].confidence.label = "too_early"
    assert codes(check(_draft(), early)) == [("rule_on_too_early", "playbook[0].based_on[0]")]


def test_rule_on_no_effect(big):
    # sim.cap_per_day.2 is labelled "none": the engine found no gain worth proposing
    d = _clean()
    d["playbook"][0] |= {"rule": {"kind": "cap_per_day", "n": 2}, "based_on": ["find.1", "sim.cap_per_day.2"]}
    assert codes(check(DraftReport.model_validate(d), big)) == [
        ("rule_on_no_effect", "playbook[0].based_on[1]")]


def test_rule_not_simulated(big):
    # review C1: n=7 is a number the model invented; the engine never simulated it
    vs = check(_with("playbook", 0, rule={"kind": "cap_per_day", "n": 7}, based_on=["find.1"]), big)
    assert codes(vs) == [("rule_not_simulated", "playbook[0].rule")]
    assert "sim.cap_per_day.7" in vs[0].detail


def test_rule_spec_must_match_the_sim_it_cites(big):
    # review C1: a daily stop at 3R citing the cap sim; the spec and its evidence disagree
    vs = check(_with("playbook", 0, rule={"kind": "daily_stop", "r_multiple": "3"},
                     based_on=["find.1", "sim.cap_per_day.1"]), big)
    assert codes(vs) == [("rule_not_simulated", "playbook[0].rule"),
                         ("rule_sim_mismatch", "playbook[0].based_on[1]")]
    # a simulated spec citing another rule's sim: its own sim is missing and the other is a mismatch
    vs = check(_with("playbook", 0, rule={"kind": "cap_per_day", "n": 2},
                     based_on=["find.1", "sim.cap_per_day.1"]), big)
    assert codes(vs) == [("rule_on_no_effect", "playbook[0].rule"),
                         ("rule_sim_mismatch", "playbook[0].based_on[1]"),
                         ("rule_sim_not_cited", "playbook[0].based_on")]


def test_rule_own_sim_label_applies_when_citing_a_strong_sim(big):
    # review C1: cap_per_day n=3 is labelled none; citing the strong skip_window sim can't rescue it
    vs = check(_with("playbook", 0, rule={"kind": "cap_per_day", "n": 3},
                     based_on=["find.1", "sim.skip_window.1030-1100"]), big)
    assert codes(vs) == [("rule_on_no_effect", "playbook[0].rule"),
                         ("rule_sim_mismatch", "playbook[0].based_on[1]"),
                         ("rule_sim_not_cited", "playbook[0].based_on")]
    early = big.model_copy(deep=True)
    for sim in early.sims:
        if sim.ref == "sim.cap_per_day.1":
            sim.confidence.label = "too_early"
    vs = check(_with("playbook", 0, based_on=["find.1"]), early)
    assert codes(vs) == [("rule_on_too_early", "playbook[0].rule"),
                         ("rule_sim_not_cited", "playbook[0].based_on")]


def test_rule_citing_its_own_sim_only_reports_once(big):
    # the label of a cited own sim is reported at based_on, not twice
    vs = check(_with("playbook", 0, rule={"kind": "cap_per_day", "n": 2},
                     based_on=["find.1", "sim.cap_per_day.2"]), big)
    assert codes(vs) == [("rule_on_no_effect", "playbook[0].based_on[1]")]


@pytest.mark.parametrize("text,phrase", [
    ("Use a wider stop on {find.1.label} trades.", "wider stop"),
    ("Set a profit target before entry.", "profit target"),
    ("Take profit sooner.", "Take profit"),
    ("Only take your best setups.", "setups"),
    ("Move your stop to breakeven.", "Move your stop"),
    ("A trailing stop would help.", "trailing stop"),
    ("Your stop loss is too tight.", "stop loss"),
    ("Pick a better entry location.", "entry location"),
])
def test_banned_rule_kind(big, text, phrase):
    vs = check(_with("playbook", 0, why=text), big)
    assert codes(vs) == [("banned_rule_kind", "playbook[0].why")]
    assert phrase in vs[0].detail


@pytest.mark.parametrize("text", [
    "Your daily stop at 1R held.",
    "Your stated stop was hit on {find.1.n} trades.",
    "The target win rate is {target.win_rate.target}.",
    "Set up your day before the open of your session.",
    "Stop trading after your first loss.",
])
def test_rule_words_that_are_not_banned_rules(big, text):
    assert check(_with("playbook", 0, why=text), big) == []


@pytest.mark.parametrize("text,phrase", [
    ("Go long after {find.1.label}.", "Go long"),
    ("go short on Mondays.", "go short"),
    ("Buy the dip instead.", "Buy the"),
    ("Sell into strength.", "Sell"),
    ("Short the open.", "Short the"),
    ("Price will rise after lunch.", "Price will"),
    ("Stay bullish.", "bullish"),
    ("The market looks bearish.", "bearish"),
    ("Trade NQ instead.", "Trade NQ"),
    ("Switch to crude.", "Switch to crude"),
    # review I2: direction + instrument, instrument + direction, price direction, fades
    ("Short NQ at the open.", "Short NQ"),
    ("Long ES into the close.", "Long ES"),
    ("ES is going to rally.", "ES is going to rally"),
    ("Expect higher prices.", "higher prices"),
    ("Lower prices are likely.", "Lower prices"),
    ("Fade the rally.", "Fade the rally"),
    ("Sell NQ on the pop.", "Sell NQ"),
    ("Buy MES at the low.", "Buy MES"),
    ("Gold looks to break out.", "Gold looks to break out"),
    ("The open is about to crash.", "about to crash"),
    ("Instead, trade MES.", "trade MES"),
    ("Trade only MES.", "Trade only MES"),
    ("Stay long the open.", "long the open"),
    ("Short the close.", "Short the close"),
])
def test_market_language(big, text, phrase):
    vs = check(_with("findings", 0, evidence=text), big)
    assert codes(vs) == [("market_language", "findings[0].evidence")]
    assert phrase in vs[0].detail


@pytest.mark.parametrize("text", [
    "A short hold time is not the issue.",
    "It was a long losing streak.",
    "Your short trades and your long trades both lost.",
    "You held losers too long.",
    "Keep the session short.",
    "The record supports this rule.",
    "You sized up after a loss.",
    "Long vs short made no difference.",
    # review I3: ordinary coaching prose
    "Look at how long the losers stay open.",
    "You cut short the session after a loss.",
    "You sold winners early.",
    "When trading MES you lost more.",
    "You get short-tempered after a loss.",
    "You were selling too soon and buying back late.",
    "Your edge fades the longer the session runs.",
    # fix round 2: hold-time prose with open/close
    "Look at how long open positions sit.",
    "Losers stay long open.",
    "You took a long close on that day.",
    "Your short open trades lost more.",
])
def test_market_language_false_positives(big, text):
    assert check(_with("findings", 0, evidence=text), big) == []


def test_finding_not_in_engine(big):
    vs = check(_with("findings", 0, finding_id="find.9", cost="find.1.impact"), big)
    assert codes(vs) == [("finding_not_in_engine", "findings[0].finding_id")]
    d = _clean()
    d["playbook"][0]["based_on"] = ["find.9", "sim.cap_per_day.1"]
    d["not_sure_yet"][0]["segment_id"] = "unsure.7"
    assert codes(check(DraftReport.model_validate(d), big)) == [
        ("finding_not_in_engine", "playbook[0].based_on[0]"),
        ("finding_not_in_engine", "not_sure_yet[0].segment_id"),
    ]


def test_target_not_in_candidates(big):
    vs = check(_with("next_100", 0, target_id="target.profit_factor"), big)
    assert codes(vs) == [("target_not_in_candidates", "next_100[0].target_id")]


def test_cost_not_a_loss(big):
    # find.3 did better than the rest: its impact is negative, a gain, not a cost
    vs = check(_with("findings", 0, finding_id="find.3", cost="find.3.impact",
                     confidence_from="find.3.confidence"), big)
    assert codes(vs) == [("cost_not_a_loss", "findings[0].cost")]
    assert "520" not in vs[0].detail  # names the field, never its value
    zero = big.model_copy(deep=True)
    zero.registry.fields["find.1.impact"].value = 0
    # the headline's {find.1.impact|abs} is no longer a loss either
    assert codes(check(_draft(), zero)) == [("abs_not_allowed", "headline"),
                                            ("cost_not_a_loss", "findings[0].cost")]


def test_cost_must_be_usd(big):
    odd = big.model_copy(deep=True)
    odd.registry.fields["find.1.impact"] = odd.registry.fields["find.1.impact"].model_copy(
        update={"kind": "count"})
    vs = check(_draft(), odd)
    # the headline's {find.1.impact|abs} is no longer money either
    assert codes(vs) == [("abs_not_allowed", "headline"), ("cost_not_a_loss", "findings[0].cost")]
    assert "usd" in vs[1].detail


# --- reporting ---------------------------------------------------------------

def _messy() -> DraftReport:
    d = _clean()
    d["headline"] = "Go long: you lost 803 on {core.nope}."
    d["findings"][1] |= {"finding_id": "find.8", "cost": "find.3.impact"}
    d["playbook"][1] |= {"why": "Use a wider stop.", "based_on": ["sim.cap_per_day.2"]}
    d["next_100"][0]["target_id"] = "target.nope"
    return DraftReport.model_validate(d)


def test_reports_all_violations_in_document_order(big):
    assert codes(check(_messy(), big)) == [
        ("unknown_ref", "headline"),
        ("bare_digit", "headline"),
        ("market_language", "headline"),
        ("finding_not_in_engine", "findings[1].finding_id"),
        ("cost_not_a_loss", "findings[1].cost"),
        ("banned_rule_kind", "playbook[1].why"),
        ("rule_on_no_effect", "playbook[1].based_on[0]"),
        ("rule_sim_mismatch", "playbook[1].based_on[0]"),
        ("rule_sim_not_cited", "playbook[1].based_on"),
        ("target_not_in_candidates", "next_100[0].target_id"),
    ]
    assert check(_messy(), big) == check(_messy(), big)


def test_violation_is_frozen_and_details_hold_no_account_names(big):
    vs = check(_messy(), big)
    assert set(Violation.model_fields) == {"code", "path", "detail"}
    with pytest.raises(ValidationError):
        vs[0].code = "bare_digit"
    for v in vs:
        assert ACCT not in v.detail and COPY not in v.detail


# --- phase 2 final review C1: money signs agree with the verbs --------------------

M = "\u2212"


def test_clean_draft_resolves_to_copy_whose_signs_match_its_verbs(big):
    # structural ruling: |abs only on a loss (find.1.impact > 0); nets and deltas signed
    from coach_engine.coach.resolve import resolve
    assert check(_draft(), big) == []
    out = resolve(_draft(), big)
    assert out.headline == ("Your third trade of the day and later cost you $674; "
                            f"overall your net is {M}$204.")
    assert out.findings[1].evidence.startswith(f"It netted {M}$550 over ")
    assert out.playbook[0].why.startswith("Stopping after your first trade would have added +$724,")
    assert out.playbook[1].why.startswith("Sitting out ")
    assert " would have added +$" in out.playbook[1].why
    assert [f.cost.display for f in out.findings] == ["$674", "$550"]


# --- structural ruling (C1/N1/R1): |abs only on a loss-like field holding a loss ---
# Fixture values: core.net < 0, find.1.net < 0, find.2.net < 0, find.3.net > 0,
# find.1.impact > 0 (it hurt), find.3.impact < 0 (it helped), sim deltas > 0,
# core.costs > 0, core.max_drawdown > 0, core.avg_win > 0, core.avg_loss < 0.

@pytest.mark.parametrize("text", [
    # either-sign fields: the unsigned amount could hide a sign, whatever the words
    "Overall your net is {core.net|abs}.",
    "You lost {core.net|abs}.",                            # even when the word agrees
    "Your profit, after costs, was {core.net|abs}.",       # re-review: nearest-noun games
    "Your gain, after costs: {core.net|abs}.",
    "Your loss, after your wins, was {find.3.net|abs}.",
    "Your loss, net of winners, was {find.3.net|abs}.",
    "Your net, after costs, is {core.net|abs}.",
    "Net of costs: {core.net|abs}.",
    "After costs: {core.net|abs}.",
    "Your net after all losses is {core.net|abs}.",
    "Your net with losers is {core.net|abs}.",
    "Your result, after costs, was {find.2.net|abs}.",
    "You didn't lose {core.net|abs}.",                     # R1 negation
    "You avoided losing {core.net|abs}.",
    "You stopped losing {core.net|abs}.",
    "You didn't make {find.3.net|abs}.",
    "Capping would have added {sim.cap_per_day.1.delta|abs}.",
    "Without those trades you would have lost {sim.cap_per_day.1.delta|abs}.",
    "Your average loss was {core.avg_loss|abs}.",
    "Your average win was {core.avg_win|abs}.",
    "Your 1R is {meta.r_usd|abs}.",                        # a risk unit, not money lost
    "Your hit rate was {core.win_rate|abs}.",              # not usd at all
    "Your median loss was {core.median_loss_pts|abs}.",
    # a loss-like field that is not a loss: the segment helped (impact < 0)
    "Skipping the opening window would likely have saved you {find.3.impact|abs}.",
    "Skipping the opening window would probably have saved you {find.3.impact|abs}.",
    "The opening window cost you {find.3.impact|abs}.",
])
def test_abs_not_allowed(big, text):
    vs = check(_draft(headline=text), big)
    assert codes(vs) == [("abs_not_allowed", "headline")], text


@pytest.mark.parametrize("text", [
    "Your third trade and later cost you {find.1.impact}.",   # +$674 for a loss
    "The cost of {find.1.impact} came from late trades.",
    "Your costs came to {core.costs}.",
    "Your worst drawdown was {core.max_drawdown}.",
    "Your early window helped by {find.3.impact}.",           # -$520 for a gain
    "Random trades would have shifted it by {find.1.confidence.baseline.p50}.",
])
def test_signed_loss(big, text):
    vs = check(_draft(headline=text), big)
    assert codes(vs) == [("signed_loss", "headline")], text


@pytest.mark.parametrize("text", [
    "It cost you {find.1.impact|abs}; your late window netted {find.2.net}.",
    "Your net was {core.net}.",
    "Net {core.net} over {core.n} decisions.",
    "{core.net} overall.",
    "You won {core.win_rate} of your trades.",
    "Capping would have added {sim.cap_per_day.1.delta}.",
    "Capping would have changed your net by {sim.cap_per_day.1.delta}.",
    "You gave back {core.max_drawdown|abs} at worst.",
    "Your worst drawdown was {core.max_drawdown|abs}.",       # no direction word needed
    "Commissions cost you {core.costs|abs}.",
    "Costs took {core.costs|abs} from you; you lost {core.costs|abs} to commissions.",
    "The opening window netted {find.3.net}.",
    "Your average loss was {core.avg_loss}.",
    "Your 1R is {meta.r_usd}.",
    "You lost {core.net}.",                                    # signed and agreeing
    "Your profit, after costs, was {core.net}.",               # the sign shows the loss
    "Skipping those trades would have saved you {find.1.impact|abs}.",
    "Skipping those trades would likely have saved you {find.1.impact|abs}.",  # hedged
    "Without them you would have made {find.1.impact|abs} more.",
    "Trading less would save you {core.costs|abs} in commissions.",
    "This cost you {find.1.impact|abs} over the period, up from last time.",
    "You gave back {find.1.impact|abs} after your second trade.",
    "Your worst drawdown took you down {core.max_drawdown|abs}.",
])
def test_signed_and_unsigned_money_that_agrees(big, text):
    assert check(_draft(headline=text), big) == [], text


@pytest.mark.parametrize("text", [
    "Overall you made {core.net}.",                       # net is a loss
    "The opening window lost {find.3.net}.",              # its net is a gain
    "Capping would have cost you {sim.cap_per_day.1.delta}.",  # the delta is a gain
    "Late trades made you {find.1.impact|abs}.",          # impact > 0: it hurt
    "You saved {core.max_drawdown|abs}.",                 # a drawdown is money lost
    "That window was a {find.3.net} loss.",               # direction noun after the ref
    "Your late trades were a {find.1.net} gain.",
    "Your early trades lost: {find.3.net}.",              # punctuation skipped
    "Your early trades lost, in total, {find.3.net}.",
    # counterfactual loss words read the raw sign too (R1)
    "Without those trades you would have lost {find.1.impact|abs}.",
    "Skipping those trades would have cost you {find.1.impact|abs}.",
    "Skipping those trades would likely have cost you {find.1.impact|abs}.",
])
def test_verb_contradicts_sign(big, text):
    vs = check(_draft(headline=text), big)
    assert codes(vs) == [("verb_contradicts_sign", "headline")], text


def test_a_word_before_and_a_noun_after_are_both_checked(big):
    # "lost" agrees with find.2.net (< 0); "gain" after it does not
    vs = check(_draft(headline="Your late window lost a {find.2.net} gain."), big)
    assert codes(vs) == [("verb_contradicts_sign", "headline")]
    assert "gain" in vs[0].detail


def test_abs_on_a_non_number(big):
    vs = check(_draft(headline="The {find.2.label|abs} window."), big)
    assert codes(vs) == [("abs_not_numeric", "headline")]


def test_abs_on_a_zero_loss_like_field_is_not_allowed(big):
    zero = big.model_copy(deep=True)
    zero.registry.fields["core.costs"] = zero.registry.fields["core.costs"].model_copy(update={"value": 0})
    vs = check(_draft(headline="Commissions cost you {core.costs|abs}."), zero)
    assert codes(vs) == [("abs_not_allowed", "headline")]
    assert check(_draft(headline="Your costs came to {core.costs}."), zero) == []


# --- phase 2 final review I1: a finding's cost and confidence are its own ----------

@pytest.mark.parametrize("cost", ["find.2.impact", "sim.cap_per_day.1.delta", "core.costs", "find.1.n"])
def test_cost_not_own_impact(big, cost):
    vs = check(_with("findings", 0, cost=cost), big)
    assert codes(vs) == [("cost_not_own_impact", "findings[0].cost")]
    assert "find.1.impact" in vs[0].detail


@pytest.mark.parametrize("conf", ["find.2.confidence", "sim.cap_per_day.2.confidence"])
def test_confidence_not_own(big, conf):
    vs = check(_with("findings", 0, confidence_from=conf), big)
    assert codes(vs) == [("confidence_not_own", "findings[0].confidence_from")]
    assert "find.1.confidence" in vs[0].detail


# --- phase 2 final review I2: a rule's spec is the engine's, field by field --------

def test_rule_spec_must_equal_the_simulated_rule(big):
    from datetime import time

    from coach_engine.simulate import SkipWindow
    d = _draft()
    # a window with seconds can't be validated any more; one built around the
    # validator still maps to sim.skip_window.1030-1100 and must not pass
    d.playbook[1].rule = SkipWindow.model_construct(start=time(10, 30, 59), end=time(11, 0, 59))
    assert d.playbook[1].rule.id == "skip_window.1030-1100"
    assert codes(check(d, big)) == [("rule_spec_differs", "playbook[1].rule")]
    # the same parameter written differently ("2.0" for 2) is not the engine's spec
    strong = big.model_copy(deep=True)
    for s in strong.sims:
        if s.ref == "sim.daily_stop.2":
            s.confidence.label = "strong"
    ok = _with("playbook", 0, rule={"kind": "daily_stop", "r_multiple": "2"},
               based_on=["sim.daily_stop.2"], why="It would have added {sim.daily_stop.2.delta|abs}.")
    assert [v for v in check(ok, strong) if v.code == "rule_spec_differs"] == []
    bad = _with("playbook", 0, rule={"kind": "daily_stop", "r_multiple": "2.0"},
                based_on=["sim.daily_stop.2"], why="It would have added {sim.daily_stop.2.delta|abs}.")
    assert ("rule_spec_differs", "playbook[0].rule") in codes(check(bad, strong))


# --- phase 2 final review I3: report structure --------------------------------------

def test_experienced_report_needs_a_finding(big):
    vs = check(_draft(findings=[]), big)
    assert codes(vs) == [("too_few_findings", "findings")]


def test_no_finding_needed_when_the_engine_has_no_costly_one(big):
    calm = big.model_copy(deep=True)
    for f in calm.findings:
        calm.registry.fields[f"{f.ref}.impact"].value = -abs(calm.registry.fields[f"{f.ref}.impact"].value)
    d = _draft(findings=[], headline="Your net is {core.net}.")
    assert codes(check(d, calm)) == []


def test_duplicates_are_rejected(big):
    d = _clean()
    d["findings"].append(d["findings"][0])
    d["playbook"].append(d["playbook"][0])
    d["next_100"].append(d["next_100"][0])
    d["not_sure_yet"].append(d["not_sure_yet"][0])
    assert codes(check(DraftReport.model_validate(d), big)) == [
        ("duplicate_item", "findings[2].finding_id"),
        ("duplicate_item", "playbook[2].rule"),
        ("duplicate_item", "next_100[1].target_id"),
        ("duplicate_item", "not_sure_yet[1].segment_id"),
    ]


def test_level_new_finding_cap(big):
    as_new = big.model_copy(update={"meta": big.meta.model_copy(update={"level": "new"})})
    d = _clean()
    d["findings"] = [{"finding_id": f"find.{i}", "title": "{find." + str(i) + ".label}",
                      "evidence": "{find." + str(i) + ".n} trades.", "cost": f"find.{i}.impact",
                      "confidence_from": f"find.{i}.confidence"} for i in (1, 2, 5, 1)]
    got = codes(check(DraftReport.model_validate(d), as_new))
    assert ("too_many_findings", "findings") in got
    d["findings"] = d["findings"][:3]
    assert ("too_many_findings", "findings") not in codes(check(DraftReport.model_validate(d), as_new))
    # experienced traders may have five
    d["findings"] = [{"finding_id": f"find.{i}", "title": "{find." + str(i) + ".label}",
                      "evidence": "{find." + str(i) + ".n} trades.", "cost": f"find.{i}.impact",
                      "confidence_from": f"find.{i}.confidence"} for i in (1, 2, 5)]
    assert "too_many_findings" not in {v.code for v in check(DraftReport.model_validate(d), big)}


# --- phase 2 final review I4: fraction and multiplier words -------------------------

@pytest.mark.parametrize("text,bad", [
    ("A third of your trades lost.", "A third of"),
    ("A quarter of your days lost.", "A quarter of"),
    ("Thirds of your days lost.", "Thirds"),
    ("Half of your trades came late.", "Half"),
    ("You doubled your size after a loss.", "doubled"),
    ("Doubles your risk.", "Doubles"),
    ("Doubling your size hurt.", "Doubling"),
    ("You tripled your size.", "tripled"),
    ("You halved your size.", "halved"),
    ("Your losses grew tenfold.", "tenfold"),
    ("A fourfold jump in size.", "fourfold"),
    ("A twofold jump in size.", "twofold"),
    ("A ten-fold jump in size.", "ten"),  # "ten" flags first
    ("You quadrupled your size.", "quadrupled"),
    ("You traded twice as often.", "twice"),
    ("You traded thrice as often.", "thrice"),
    ("Most of a percent.", "percent"),
    ("Most of a per cent.", "per cent"),
])
def test_fraction_and_multiplier_words(big, text, bad):
    vs = check(_draft(headline=text), big)
    assert [v.code for v in vs] == ["bare_digit"], (text, vs)
    assert f"'{bad}'" in vs[0].detail


@pytest.mark.parametrize("text", [
    "Double-check your log after each session.",
    "Double check your log.",
    "You double-checked every fill.",
    "Your third trade lost the most.",
    "It held in both halves of your history.",
    "You kept doubling down on losers.",
])
def test_fraction_words_that_are_not_numbers(big, text):
    assert check(_draft(headline=text), big) == []


# --- phase 2 final review I5: stop placement, entries and price signals -------------

@pytest.mark.parametrize("text,code", [
    ("Use a stop under the swing low.", "banned_rule_kind"),
    ("Hold your stop at the low.", "banned_rule_kind"),
    ("Take your profit at the high.", "banned_rule_kind"),
    ("Exit at the high.", "banned_rule_kind"),
    ("Enter on the pullback.", "banned_rule_kind"),
    ("Wait for a breakout before entering.", "banned_rule_kind"),
    ("Sell when price hits resistance.", "market_language"),
    ("Buy above VWAP.", "market_language"),
    ("Try taking profits sooner.", "banned_rule_kind"),
    ("Profit-taking came too early.", "banned_rule_kind"),
    ("Use a scale-out plan.", "banned_rule_kind"),
    ("Try scaling out.", "banned_rule_kind"),
])
def test_stop_entry_and_signal_phrasing(big, text, code):
    vs = check(_with("playbook", 0, why=text), big)
    assert code in {v.code for v in vs}, (text, vs)
    assert {v.code for v in vs} <= {"banned_rule_kind", "market_language"}


@pytest.mark.parametrize("text", [
    "Take a hard stop for the day after your second loss.",
    "Stop at the end of your window.",
    "Stop trading after your first loss.",
    "You were selling too soon and buying back late.",
    "Your daily stop at 1R held.",
])
def test_rule_and_market_phrasing_that_passes(big, text):
    assert check(_with("playbook", 0, why=text), big) == []


# --- T16 M3: "next 100" only as "next 100 trades" -----------------------------------

@pytest.mark.parametrize("text,bad", [
    ("Over the next 100 days, hold {core.win_rate}.", "100"),
    ("Next 100 dollars.", "100"),
    ("Over the next 100, hold {core.win_rate}.", "100"),
])
def test_next_100_needs_trades(big, text, bad):
    vs = check(_draft(headline=text), big)
    assert [v.code for v in vs] == ["bare_digit"]
    assert f"'{bad}'" in vs[0].detail


# --- phase 2 residual N3: descriptive phrasing passes, "into the close" flags -------

@pytest.mark.parametrize("text", [
    "Selling after a loss was your most common mistake.",
    "You took profits too early on most winners.",
])
def test_descriptive_trading_phrases_pass(big, text):
    assert check(_draft(headline=text), big) == [], text


@pytest.mark.parametrize("text,code", [
    ("Sell into the close only.", "market_language"),
    ("Buy at the open.", "market_language"),
    ("Sell after the open.", "market_language"),
    ("Stop taking profits early.", "banned_rule_kind"),
    ("Take profits sooner.", "banned_rule_kind"),
])
def test_trading_calls_still_flag(big, text, code):
    assert code in {v.code for v in check(_draft(headline=text), big)}, text


# --- ruling R2: a clause-initial imperative buy/sell/short/go long always flags ----

@pytest.mark.parametrize("text", [
    # re-review R2 probes: "after" no longer shields a trade signal
    "Buy after a red day.",
    "Sell after a green day.",
    "Buy after a big drop.",
    "Buy after a break.",
    "Sell after the break.",
    "Buy after a stop run.",
    "Buy after losing days.",
    "Sell after a winning streak.",
    "Buy after a loss.",                       # even after the trader's own result
    "Sell now.",
    "Buy.",
    "Go long after a red day.",
    "Go short.",
    "Short after a big drop.",
    "After a red day, buy.",                   # clause-initial after a comma
    "Your plan: buy after a red day.",
    "Your numbers are clear \u2014 sell after a winning streak.",
    "Buy (after a red day).",
    "Then sell after a winning streak.",
    "Never buy after a red day.",
    "Don't sell after a loss.",
    "Selling after a red day works.",          # "after" exempt only before the trader's result
    # advice framed as a condition
    "If you buy above VWAP, you lose.",
    "If you buy above VWAP you win more.",
    "When you sell into strength, you win.",
    "Whenever you go long after a gap, you lose.",
    # fail closed: the present tense after "you" reads as an instruction too
    "You buy at the open more than any other time.",
    "You usually buy at support.",
    "Traders like you buy at the open.",
])
def test_imperative_and_conditional_trade_calls_flag(big, text):
    assert "market_language" in {v.code for v in check(_draft(headline=text), big)}, text


@pytest.mark.parametrize("text", [
    "You bought after a loss more often than after a win.",   # past tense
    "You sold winners early.",
    "You sold winners too early on most days.",
    "You sold at a loss more often in the afternoon.",
    "When you sold winners early, you gave back the most.",
    "If you bought after a loss, you lost more.",
    "You were selling too soon.",
    "Selling after a loss was your most common mistake.",     # gerund subject
    "Selling after a winning streak was your most common mistake.",
    "Buying power was not the issue.",
    "Short trades lost more than long trades.",               # "short" as an adjective
    "Short holds hurt you most.",
    "Short and long trades both lost.",
    "Shorter holds lost more.",
    "Buy orders filled late.",
])
def test_past_tense_gerunds_and_adjectives_pass(big, text):
    assert check(_draft(headline=text), big) == [], text
