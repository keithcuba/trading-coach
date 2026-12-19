from datetime import date
from decimal import Decimal

import pytest

from coach_engine.coach.resolve import (
    ResolvedReport,
    ResolvedStat,
    UnknownRefError,
    format_value,
    rule_text,
    resolve,
)
from coach_engine.coach.schema import REF_PATTERN, DraftReport
from coach_engine.result import EngineResult, Field, FieldRegistry

M = "\u2212"  # Unicode minus


def f(value, kind) -> Field:
    return Field(value=value, kind=kind)


def _result(fields: dict[str, Field]) -> EngineResult:
    # resolve() reads only the registry; the other sections are irrelevant here
    return EngineResult.model_construct(registry=FieldRegistry(fields=fields))


# --- brief tests -------------------------------------------------------------

def test_formats():
    assert format_value(f(Decimal("-1510.0"), "usd")) == f"{M}$1,510"
    assert format_value(f(Decimal("0.299"), "pct")) == "29.9%"
    assert format_value(f(Decimal("2.3125"), "ratio")) == "2.31:1"
    assert format_value(f(Decimal("3.5"), "pts")) == "3.50 pt"


def test_unknown_ref_raises():
    draft = DraftReport.model_validate({
        "headline": "You made {core.net} and {core.nope}.",
        "where_you_stand": ["core.net"],
        "findings": [], "playbook": [], "next_100": [], "not_sure_yet": [],
    })
    with pytest.raises(UnknownRefError, match="core.nope") as exc:
        resolve(draft, _result({"core.net": f(Decimal("10"), "usd")}))
    assert isinstance(exc.value, KeyError)
    assert exc.value.ref == "core.nope"


def test_numeric_ref_raises_not_passes_through():
    # {5.0} passes the schema (ref-shaped) but is no field id: never left in the prose
    draft = DraftReport.model_validate({
        "headline": "You made {5.0}.", "where_you_stand": ["core.net"],
        "findings": [], "playbook": [], "next_100": [], "not_sure_yet": [],
    })
    with pytest.raises(UnknownRefError) as exc:
        resolve(draft, _result({"core.net": f(Decimal("10"), "usd")}))
    assert exc.value.ref == "5.0"


# --- controller extras -------------------------------------------------------

@pytest.mark.parametrize("value,expected", [
    (Decimal("290"), "+$290"),
    (Decimal("1234567.4"), "+$1,234,567"),
    (Decimal("100"), "+$100"),
    (Decimal("100.5"), "+$101"),  # half up, whole dollars at $100+
    (Decimal("-45.2"), f"{M}$45.20"),
    (Decimal("7.05"), "+$7.05"),
    (Decimal("0.005"), "+$0.01"),
    (Decimal("99.996"), "+$100"),  # rounds into the whole-dollar range
    (Decimal("-99.99"), f"{M}$99.99"),
    (Decimal("0"), "$0"),
    (Decimal("0.00"), "$0"),
    (Decimal("-0.001"), "$0"),  # rounds to zero: no sign
    (0, "$0"),
    (-12, f"{M}$12.00"),
])
def test_usd(value, expected):
    assert format_value(f(value, "usd")) == expected


@pytest.mark.parametrize("value,expected", [
    (Decimal("-0.0525"), f"{M}5.3%"),  # half up away from zero
    (Decimal("0.0005"), "0.1%"),
    (Decimal("1"), "100.0%"),
    (Decimal("0"), "0.0%"),
    (Decimal("-0.0001"), "0.0%"),  # rounds to zero: no sign
])
def test_pct(value, expected):
    assert format_value(f(value, "pct")) == expected


def test_pts_and_ratio_negative_and_rounding():
    assert format_value(f(Decimal("-2.125"), "pts")) == f"{M}2.13 pt"
    assert format_value(f(Decimal("0.005"), "ratio")) == "0.01:1"
    assert format_value(f(Decimal("12"), "ratio")) == "12.00:1"


@pytest.mark.parametrize("value,expected", [
    (7, "7"), (1234, "1,234"), (1234567, "1,234,567"), (Decimal("1000"), "1,000"), (-1500, f"{M}1,500"),
])
def test_count(value, expected):
    assert format_value(f(value, "count")) == expected


@pytest.mark.parametrize("seconds,expected", [
    (Decimal("0"), "0s"),
    (Decimal("42"), "42s"),
    (Decimal("59.5"), "1m 0s"),  # half up to whole seconds first
    (Decimal("60"), "1m 0s"),
    (Decimal("90.5"), "1m 31s"),
    (Decimal("754"), "12m 34s"),
    (Decimal("3599"), "59m 59s"),
    (Decimal("3600"), "1h 0m"),
    (Decimal("3725"), "1h 2m"),  # seconds dropped at an hour or more
    (Decimal("9000"), "2h 30m"),
])
def test_time_is_seconds(seconds, expected):
    assert format_value(f(seconds, "time")) == expected


def test_date_and_text():
    assert format_value(f(date(2026, 3, 5), "date")) == "2026-03-05"
    assert format_value(f("worth_testing", "text")) == "worth_testing"
    assert format_value(f("ACC1: 3 fills had no time zone", "text")) == "ACC1: 3 fills had no time zone"


def test_resolve_full_report():
    fields = {
        "core.net": f(Decimal("-1510.40"), "usd"),
        "core.win_rate": f(Decimal("0.299"), "pct"),
        "core.n": f(1234, "count"),
        "core.median_hold_s": f(Decimal("754"), "time"),
        "find.1.impact": f(Decimal("290"), "usd"),
        "find.1.confidence.label": f("strong", "text"),
        "seg.size.1.rr_achieved": f(Decimal("2.3125"), "ratio"),
        "seg.size.1.avg_loss_pts": f(Decimal("3.5"), "pts"),
        "sim.cap_per_day.2.delta": f(Decimal("45.2"), "usd"),
        "target.win_rate.target": f(Decimal("0.35"), "pct"),
        "unsure.1.confidence.trades_needed": f(40, "count"),
        "meta.date_from": f(date(2026, 1, 2), "date"),
    }
    draft = DraftReport.model_validate({
        "headline": "Since {meta.date_from} you netted {core.net} over {core.n} decisions.",
        "where_you_stand": ["core.net", "core.win_rate"],
        "findings": [{
            "finding_id": "find.1",
            "title": "Big size cost you {find.1.impact}",
            "evidence": "Reward to risk {seg.size.1.rr_achieved}, average loss {seg.size.1.avg_loss_pts}, "
                        "held {core.median_hold_s}; confidence {find.1.confidence.label}.",
            "cost": "find.1.impact",
            "confidence_from": "find.1.confidence",
        }],
        "playbook": [{
            "rule": {"kind": "cap_per_day", "n": 2},
            "why": "Capping would have added {sim.cap_per_day.2.delta}.",
            "based_on": ["find.1", "sim.cap_per_day.2"],
        }],
        "next_100": [{"target_id": "target.win_rate", "why": "Aim for {target.win_rate.target}."}],
        "not_sure_yet": [{"segment_id": "unsure.1", "note": "Need {unsure.1.confidence.trades_needed} more."}],
    })

    out = resolve(draft, _result(fields))

    assert isinstance(out, ResolvedReport)
    assert out.footer == "Not investment advice."
    assert out.headline == f"Since 2026-01-02 you netted {M}$1,510 over 1,234 decisions."
    fd = out.findings[0]
    assert fd.title == "Big size cost you +$290"
    assert fd.evidence == "Reward to risk 2.31:1, average loss 3.50 pt, held 12m 34s; confidence strong."
    # ids kept; cost is resolved to an unsigned dollar magnitude (the label says cost)
    assert (fd.finding_id, fd.confidence_from) == ("find.1", "find.1.confidence")
    assert fd.cost == ResolvedStat(field_id="find.1.impact", display="$290")
    assert out.where_you_stand == [
        ResolvedStat(field_id="core.net", display=f"{M}$1,510"),
        ResolvedStat(field_id="core.win_rate", display="29.9%"),
    ]
    assert out.playbook[0].rule == draft.playbook[0].rule
    assert out.playbook[0].based_on == ["find.1", "sim.cap_per_day.2"]
    assert out.playbook[0].why == "Capping would have added +$45.20."
    assert out.next_100[0].target_id == "target.win_rate"
    assert out.next_100[0].why == "Aim for 35.0%."
    assert out.not_sure_yet[0].segment_id == "unsure.1"
    assert out.not_sure_yet[0].note == "Need 40 more."
    # every ref substituted: no `{field.id}` left anywhere in the output
    assert not REF_PATTERN.search(out.model_dump_json())


def test_text_without_refs_passes_through():
    draft = DraftReport.model_validate({
        "headline": "A plain headline with no numbers.",
        "where_you_stand": ["core.net"],
        "findings": [], "playbook": [], "next_100": [],
        "not_sure_yet": [{"segment_id": "unsure.1", "note": ""}],
    })
    out = resolve(draft, _result({"core.net": f(Decimal("10"), "usd")}))
    assert out.headline == "A plain headline with no numbers."
    assert out.not_sure_yet[0].note == ""


# --- fix round 1: num and R kinds, resolved stats and cost ---------------------

@pytest.mark.parametrize("value,expected", [
    (Decimal("3.2"), "3.20"),
    (Decimal("1.954954954954954954954954955"), "1.95"),
    (Decimal("0.7551842424"), "0.76"),
    (Decimal("1.005"), "1.01"),  # half up
    (Decimal("-0.5"), f"{M}0.50"),
    (Decimal("-0.004"), "0.00"),  # rounds to zero: no sign
    (2, "2.00"),
])
def test_num(value, expected):
    assert format_value(f(value, "num")) == expected


@pytest.mark.parametrize("value,expected", [
    (Decimal("-1"), f"{M}1.00R"),
    (Decimal("2"), "2.00R"),
    (Decimal("1.5"), "1.50R"),
    (Decimal("0.125"), "0.13R"),
    (Decimal("-0.001"), "0.00R"),
])
def test_r(value, expected):
    assert format_value(f(value, "r")) == expected


@pytest.mark.parametrize("kind", ["num", "r"])
def test_new_kinds_json_round_trip_as_decimal(kind):
    fld = f(Decimal("1.954954954954954954954954955"), kind)
    back = Field.model_validate_json(fld.model_dump_json())
    assert back == fld
    assert isinstance(back.value, Decimal)


@pytest.mark.parametrize("value,expected", [
    (Decimal("-1849.4"), "$1,849"),
    (Decimal("1849.4"), "$1,849"),
    (Decimal("-45.2"), "$45.20"),
    (Decimal("99.996"), "$100"),
    (Decimal("0.001"), "$0"),
])
def test_cost_is_unsigned_dollar_magnitude(value, expected):
    draft = _draft(cost="find.1.impact")
    out = resolve(draft, _result({**_BASE, "find.1.impact": f(value, "usd")}))
    assert out.findings[0].cost == ResolvedStat(field_id="find.1.impact", display=expected)


_BASE = {
    "core.net": f(Decimal("-1510.40"), "usd"),
    "core.trades_per_day": f(Decimal("3.2"), "num"),
    "find.1.impact": f(Decimal("1849"), "usd"),
    "find.1.confidence.label": f("strong", "text"),
    "find.1.confidence.trades_needed": f(40, "count"),
}


def _draft(*, stand=("core.net",), cost="find.1.impact", conf="find.1.confidence") -> DraftReport:
    return DraftReport.model_validate({
        "headline": "Plain.",
        "where_you_stand": list(stand),
        "findings": [{"finding_id": "find.1", "title": "t", "evidence": "e",
                      "cost": cost, "confidence_from": conf}],
        "playbook": [], "next_100": [], "not_sure_yet": [],
    })


def test_where_you_stand_resolves_each_stat():
    out = resolve(_draft(stand=("core.net", "core.trades_per_day")), _result(_BASE))
    assert out.where_you_stand == [
        ResolvedStat(field_id="core.net", display=f"{M}$1,510"),
        ResolvedStat(field_id="core.trades_per_day", display="3.20"),
    ]


@pytest.mark.parametrize(("ref", "value", "expected"), [
    # drawdowns, costs and impacts are loss-like: a magnitude, never "+$1,862"
    ("core.max_drawdown", Decimal("1862.20"), "$1,862"),
    ("acct.a.max_dd_eod", Decimal("450"), "$450"),
    ("acct.a.max_dd_realized", Decimal("45.204"), "$45.20"),
    ("acct.a.est_intraday_trailing", Decimal("0"), "$0"),
    ("core.costs", Decimal("12.5"), "$12.50"),
    ("find.1.impact", Decimal("1849"), "$1,849"),
    # a negative loss-like value is a gain: it keeps its sign
    ("core.costs", Decimal("-3.10"), f"{M}$3.10"),
    # signed P&L stats keep their sign
    ("core.avg_loss", Decimal("-32.83"), f"{M}$32.83"),
    ("core.avg_win", Decimal("41"), "+$41.00"),
    ("core.net", Decimal("-2009"), f"{M}$2,009"),
])
def test_where_you_stand_loss_like_is_unsigned_magnitude(ref, value, expected):
    fields = {**_BASE, ref: f(value, "usd")}
    out = resolve(_draft(stand=(ref,)), _result(fields))
    assert out.where_you_stand == [ResolvedStat(field_id=ref, display=expected)]


def test_unknown_where_you_stand_raises():
    with pytest.raises(UnknownRefError) as exc:
        resolve(_draft(stand=("core.net", "core.nett")), _result(_BASE))
    assert exc.value.ref == "core.nett"


def test_unknown_cost_raises():
    with pytest.raises(UnknownRefError) as exc:
        resolve(_draft(cost="find.1.impactt"), _result(_BASE))
    assert exc.value.ref == "find.1.impactt"


def test_cost_must_be_usd():
    with pytest.raises(ValueError, match="usd"):
        resolve(_draft(cost="core.trades_per_day"), _result(_BASE))


@pytest.mark.parametrize("conf", [
    "find.2.confidence",  # no such group
    "find.1.confidence.label",  # a leaf, not a group prefix: nothing starts with it + "."
    "find.1.conf",  # a partial component is not a prefix
])
def test_unknown_confidence_from_raises(conf):
    with pytest.raises(UnknownRefError) as exc:
        resolve(_draft(conf=conf), _result(_BASE))
    assert exc.value.ref == conf


# --- phase 2 final review ------------------------------------------------------

@pytest.mark.parametrize("value,expected", [
    # T15 M1: round the original value once, not the cent-rounded one again
    (Decimal("100.495"), "+$100"),
    (Decimal("150.495"), "+$150"),
    (Decimal("-100.495"), f"{M}$100"),
    (Decimal("99.995"), "+$100"),  # rounds into the whole-dollar range
    (Decimal("100.5"), "+$101"),
])
def test_usd_rounds_the_original_value_once(value, expected):
    assert format_value(f(value, "usd")) == expected


@pytest.mark.parametrize("value,kind,expected", [
    (Decimal("-674.4"), "usd", "$674"),
    (Decimal("674.4"), "usd", "$674"),
    (Decimal("-45.2"), "usd", "$45.20"),
    (Decimal("-100.495"), "usd", "$100"),
    (Decimal("-0.001"), "usd", "$0"),
    (Decimal("-0.299"), "pct", "29.9%"),
    (Decimal("-3.5"), "pts", "3.50 pt"),
    (Decimal("-2.3125"), "ratio", "2.31:1"),
    (Decimal("-3.2"), "num", "3.20"),
    (Decimal("-1"), "r", "1.00R"),
    (-1234, "count", "1,234"),
    (Decimal("-754"), "time", "12m 34s"),
])
def test_format_value_unsigned(value, kind, expected):
    assert format_value(f(value, kind), unsigned=True) == expected


@pytest.mark.parametrize("value,kind", [(date(2026, 1, 2), "date"), ("strong", "text")])
def test_unsigned_needs_a_number(value, kind):
    with pytest.raises(ValueError, match="abs"):
        format_value(f(value, kind), unsigned=True)


def test_abs_ref_resolves_to_the_unsigned_magnitude():
    fields = {**_BASE, "find.1.net": f(Decimal("-550"), "usd")}
    draft = DraftReport.model_validate({
        "headline": "It cost you {find.1.impact|abs}; it netted {find.1.net}; net {core.net}.",
        "where_you_stand": ["core.net"], "findings": [], "playbook": [], "next_100": [],
        "not_sure_yet": [],
    })
    out = resolve(draft, _result(fields))
    assert out.headline == f"It cost you $1,849; it netted {M}$550; net {M}$1,510."


def _headline(text: str) -> DraftReport:
    return DraftReport.model_validate({
        "headline": text, "where_you_stand": ["core.net"], "findings": [], "playbook": [],
        "next_100": [], "not_sure_yet": [],
    })


@pytest.mark.parametrize("ref,value", [
    ("find.1.net", Decimal("-550")),        # either-sign fields never lose their sign
    ("core.net", Decimal("-1510.40")),
    ("sim.cap_per_day.1.delta", Decimal("724")),
    ("meta.r_usd", Decimal("21.24")),       # 1R is a risk unit, not money lost
    ("find.1.impact", Decimal("-520")),     # an impact that helped
    ("core.costs", Decimal("0")),           # not a loss: <= 0
])
def test_resolve_refuses_abs_outside_a_loss(ref, value):
    # the structural sign guarantee holds even if check() was skipped
    fields = {**_BASE, ref: f(value, "usd")}
    with pytest.raises(ValueError, match="abs"):
        resolve(_headline("It came to {" + ref + "|abs}."), _result(fields))


@pytest.mark.parametrize("ref,value,expected", [
    ("find.1.impact", Decimal("1849"), "$1,849"),
    ("seg.time.1030-1100.impact", Decimal("549.6"), "$550"),
    ("core.costs", Decimal("173.6"), "$174"),
    ("core.max_drawdown", Decimal("231.16"), "$231"),
    ("acct.ACC1.max_dd_eod", Decimal("80"), "$80.00"),
    ("acct.ACC1.max_dd_realized", Decimal("75"), "$75.00"),
    ("acct.ACC1.est_intraday_trailing", Decimal("90"), "$90.00"),
    ("find.1.confidence.baseline.p50", Decimal("84.4"), "$84.40"),
])
def test_resolve_allows_abs_on_a_loss(ref, value, expected):
    fields = {**_BASE, ref: f(value, "usd")}
    assert resolve(_headline("It cost you {" + ref + "|abs}."), _result(fields)).headline == \
        f"It cost you {expected}."


# --- display fields: targets, confidence labels, rule sentences -----------------
# The web shows these strings as they are; the engine, never the model, writes them.

def _report(*, next_100=(), playbook=(), findings=None) -> DraftReport:
    return DraftReport.model_validate({
        "headline": "Plain.", "where_you_stand": ["core.net"],
        "findings": findings if findings is not None else [],
        "playbook": list(playbook), "next_100": list(next_100), "not_sure_yet": [],
    })


def test_full_report_carries_display_fields():
    fields = {
        "core.net": f(Decimal("-1510.40"), "usd"),
        "find.1.impact": f(Decimal("290"), "usd"),
        "find.1.confidence.label": f("worth_testing", "text"),
        "target.win_rate.baseline": f(Decimal("0.4172"), "pct"),
        "target.win_rate.target": f(Decimal("0.45"), "pct"),
    }
    draft = _report(
        findings=[{"finding_id": "find.1", "title": "t", "evidence": "e", "cost": "find.1.impact",
                   "confidence_from": "find.1.confidence"}],
        playbook=[{"rule": {"kind": "cap_per_day", "n": 2}, "why": "w", "based_on": ["find.1"]}],
        next_100=[{"target_id": "target.win_rate", "why": "w"}],
    )
    out = resolve(draft, _result(fields))
    fd = out.findings[0]
    assert (fd.confidence, fd.confidence_label) == ("worth_testing", "Worth testing")
    assert out.playbook[0].rule_text == "At most 2 trades a day"
    t = out.next_100[0]
    assert (t.baseline_display, t.target_display) == ("41.7%", "45.0%")


@pytest.mark.parametrize("label,text", [
    ("strong", "Strong"),
    ("worth_testing", "Worth testing"),
    ("too_early", "Too early to tell"),
    ("none", "Not clear"),
])
def test_confidence_label(label, text):
    out = resolve(_draft(), _result({**_BASE, "find.1.confidence.label": f(label, "text")}))
    assert (out.findings[0].confidence, out.findings[0].confidence_label) == (label, text)


def test_confidence_needs_its_label_field():
    fields = {k: v for k, v in _BASE.items() if k != "find.1.confidence.label"}
    with pytest.raises(UnknownRefError) as exc:
        resolve(_draft(), _result(fields))
    assert exc.value.ref == "find.1.confidence.label"


def test_unknown_confidence_label_value_raises():
    with pytest.raises(ValueError, match="confidence label"):
        resolve(_draft(), _result({**_BASE, "find.1.confidence.label": f("maybe", "text")}))


@pytest.mark.parametrize("baseline,target,expected", [
    # usd targets keep the usd rule: always signed, $0 unsigned, whole dollars at $100+
    (Decimal("-12.4"), Decimal("8.1"), (f"{M}$12.40", "+$8.10")),
    (Decimal("-0.001"), Decimal("0"), ("$0", "$0")),
    (Decimal("-150.5"), Decimal("100.495"), (f"{M}$151", "+$100")),
])
def test_usd_target_display(baseline, target, expected):
    fields = {"core.net": f(Decimal("1"), "usd"),
              "target.expectancy.baseline": f(baseline, "usd"),
              "target.expectancy.target": f(target, "usd")}
    out = resolve(_report(next_100=[{"target_id": "target.expectancy", "why": ""}]), _result(fields))
    assert (out.next_100[0].baseline_display, out.next_100[0].target_display) == expected


def test_target_without_a_baseline():
    # the starter goal has no baseline: the engine leaves the field out of the registry
    fields = {"core.net": f(Decimal("1"), "usd"), "target.starter_trades.target": f(50, "count")}
    out = resolve(_report(next_100=[{"target_id": "target.starter_trades", "why": ""}]), _result(fields))
    assert (out.next_100[0].baseline_display, out.next_100[0].target_display) == (None, "50")


def test_target_display_rounds_half_up():
    fields = {"core.net": f(Decimal("1"), "usd"),
              "target.trades_per_day.baseline": f(Decimal("3.405"), "num"),
              "target.trades_per_day.target": f(Decimal("2"), "num")}
    out = resolve(_report(next_100=[{"target_id": "target.trades_per_day", "why": ""}]), _result(fields))
    assert (out.next_100[0].baseline_display, out.next_100[0].target_display) == ("3.41", "2.00")


def test_unknown_target_raises():
    with pytest.raises(UnknownRefError) as exc:
        resolve(_report(next_100=[{"target_id": "target.win_rate", "why": ""}]),
                _result({"core.net": f(Decimal("1"), "usd")}))
    assert exc.value.ref == "target.win_rate.target"


@pytest.mark.parametrize("rule,text", [
    ({"kind": "cap_per_day", "n": 1}, "At most 1 trade a day"),
    ({"kind": "cap_per_day", "n": 3}, "At most 3 trades a day"),
    ({"kind": "daily_stop", "r_multiple": "2"}, "Stop for the day once you are down 2R"),
    ({"kind": "daily_stop", "r_multiple": "1.50"}, "Stop for the day once you are down 1.5R"),
    ({"kind": "skip_window", "start": "09:30", "end": "09:40"}, "No new trades from 09:30 to 09:40 ET"),
    ({"kind": "no_size_up_after_loss"}, "Don't size up after a loss"),
    ({"kind": "cooldown", "minutes": 1}, "After a losing trade, wait 1 minute before the next entry"),
    ({"kind": "cooldown", "minutes": 10}, "After a losing trade, wait 10 minutes before the next entry"),
    ({"kind": "max_size", "n": 1}, "Trade at most 1 contract"),
    ({"kind": "max_size", "n": 2}, "Trade at most 2 contracts"),
])
def test_rule_text(rule, text):
    out = resolve(_report(playbook=[{"rule": rule, "why": "", "based_on": ["find.1"]}]),
                  _result({"core.net": f(Decimal("1"), "usd")}))
    assert out.playbook[0].rule_text == text
    assert rule_text(out.playbook[0].rule) == text


def test_display_strings_hold_no_refs_and_no_ascii_minus():
    fields = {"core.net": f(Decimal("1"), "usd"),
              "target.expectancy.baseline": f(Decimal("-12.4"), "usd"),
              "target.expectancy.target": f(Decimal("-1"), "usd")}
    out = resolve(_report(next_100=[{"target_id": "target.expectancy", "why": ""}]), _result(fields))
    assert "-" not in (out.next_100[0].baseline_display or "") + (out.next_100[0].target_display or "")


def test_report_stored_before_display_fields_still_loads():
    # reports stored before these fields existed are read back (a cycle's previous report)
    old = {
        "headline": "h", "where_you_stand": [{"field_id": "core.net", "display": "$0"}],
        "findings": [{"finding_id": "find.1", "title": "t", "evidence": "e",
                      "cost": {"field_id": "find.1.impact", "display": "$1"},
                      "confidence_from": "find.1.confidence"}],
        "playbook": [{"rule": {"kind": "max_size", "n": 1}, "why": "w", "based_on": ["find.1"]}],
        "next_100": [{"target_id": "target.win_rate", "why": "w"}],
        "not_sure_yet": [], "footer": "Not investment advice.",
    }
    r = ResolvedReport.model_validate(old)
    assert r.findings[0].confidence_label is None and r.findings[0].confidence is None
    assert r.playbook[0].rule_text is None
    assert (r.next_100[0].baseline_display, r.next_100[0].target_display) == (None, None)
