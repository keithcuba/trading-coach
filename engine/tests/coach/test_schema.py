import json

import pytest
from pydantic import ValidationError

from coach_engine.coach.schema import (
    REF_PATTERN,
    DraftReport,
    draft_report_json_schema,
    extract_ref_tokens,
    extract_refs,
)
from coach_engine.ids import FIELD_ID
from coach_engine.simulate import CapPerDay, SkipWindow


def _finding(i: int) -> dict:
    return {
        "finding_id": f"find.{i}",
        "title": "Trades after a loss cost you {find.%d.impact}" % i,
        "evidence": "won {seg.size.1.win_rate} on {seg.size.1.n} trades",
        "cost": f"find.{i}.impact",
        "confidence_from": f"find.{i}.confidence",
    }


def _report(**over) -> dict:
    base = {
        "headline": "Your first hour made {seg.window.0930.net}; the rest gave back {core.net}.",
        "where_you_stand": ["core.net", "core.win_rate"],
        "findings": [_finding(1), _finding(2), _finding(3)],
        "playbook": [
            {
                "rule": {"kind": "cap_per_day", "n": 2},
                "why": "Your third trade of the day lost {seg.nth.3plus.net}.",
                "based_on": ["find.1", "sim.cap_per_day.2"],
            },
            {
                "rule": {"kind": "skip_window", "start": "09:50:00", "end": "10:30:00"},
                "why": "That window lost {seg.window.0950.net}.",
                "based_on": ["find.2"],
            },
        ],
        "next_100": [{"target_id": "target.win_rate", "why": "Break-even needs {target.win_rate.value}."}],
        "not_sure_yet": [{"segment_id": "unsure.1", "note": "Need {unsure.1.trades_needed} more trades."}],
    }
    base.update(over)
    return base


# --- brief tests -------------------------------------------------------------

def test_schema_rejects_six_findings():
    with pytest.raises(ValidationError):
        DraftReport.model_validate(_report(findings=[_finding(i) for i in range(1, 7)]))
    assert len(DraftReport.model_validate(_report(findings=[_finding(i) for i in range(1, 6)])).findings) == 5


def test_refs_extracted():
    assert extract_refs("won {seg.size.1.win_rate} on {seg.size.1.n} trades") == [
        "seg.size.1.win_rate", "seg.size.1.n"]
    assert extract_refs("{core.net} then {core.net} again") == ["core.net", "core.net"]
    assert extract_refs("no refs here") == []
    assert REF_PATTERN.search("x {core.net} y").group(1) == "core.net"


def test_json_schema_exports():
    schema = draft_report_json_schema()
    assert isinstance(schema, dict)
    assert schema["type"] == "object"
    assert set(schema["required"]) == {
        "headline", "where_you_stand", "findings", "playbook", "next_100", "not_sure_yet"}
    text = json.dumps(schema)
    assert '"discriminator"' in text or '"oneOf"' in text or '"anyOf"' in text
    assert "cap_per_day" in text and "skip_window" in text
    assert json.loads(text) == schema


# --- controller extras -------------------------------------------------------

@pytest.mark.parametrize("bad", [
    "lost {core.net",          # unclosed
    "lost core.net}",          # stray close
    "lost {net}",              # not a field id (one component)
    "lost {core..net}",        # empty component
    "lost {{core.net}}",       # doubled braces
    "lost { core.net }",       # spaces inside
    "a {} b",
])
def test_malformed_braces_rejected(bad):
    with pytest.raises(ValidationError):
        DraftReport.model_validate(_report(headline=bad))


def test_field_id_starts_with_a_letter():
    assert FIELD_ID.fullmatch("seg.time.0930-0940.net")
    assert FIELD_ID.fullmatch("sim.daily_stop.1_5.delta")
    for bad in ["5.0", "1.net", "_a.b", "-a.b"]:
        assert not FIELD_ID.fullmatch(bad)
    with pytest.raises(ValidationError):
        DraftReport.model_validate(_report(where_you_stand=["5.0"]))


def test_numeric_ref_is_kept_for_the_checker():
    # {5.0} is ref-shaped: the schema lets it through so the checker reports it as
    # unknown_ref, instead of a brace error or a bare number.
    r = DraftReport.model_validate(_report(headline="Lost {5.0} after {core.net}"))
    assert extract_refs(r.headline) == ["core.net"]
    assert extract_ref_tokens(r.headline) == ["5.0", "core.net"]
    assert REF_PATTERN.search("{5.0}") is None


def test_bare_digits_left_to_checker():
    # Digits outside refs are the checker's bare_digit violation, not a schema error.
    r = DraftReport.model_validate(_report(headline="Lost 803 dollars after {core.net}"))
    assert r.headline.startswith("Lost 803")


@pytest.mark.parametrize("bad", ["finding.1", "find.x", "find.1.impact", "find.", "find.1\n"])
def test_invalid_finding_id_rejected(bad):
    f = _finding(1) | {"finding_id": bad}
    with pytest.raises(ValidationError):
        DraftReport.model_validate(_report(findings=[f]))


def test_item_ids_validated():
    with pytest.raises(ValidationError):
        DraftReport.model_validate(_report(not_sure_yet=[{"segment_id": "find.1", "note": "x"}]))
    with pytest.raises(ValidationError):
        DraftReport.model_validate(_report(next_100=[{"target_id": "target.a.b", "why": "x"}]))
    with pytest.raises(ValidationError):
        DraftReport.model_validate(_report(where_you_stand=["net"]))
    with pytest.raises(ValidationError):
        DraftReport.model_validate(_report(where_you_stand=[]))


def test_based_on_accepts_sim_ref_and_rejects_others():
    r = DraftReport.model_validate(_report())
    assert r.playbook[0].based_on == ["find.1", "sim.cap_per_day.2"]
    for good in [["sim.no_size_up_after_loss"], ["sim.skip_window.1030-1100"], ["sim.daily_stop.1_5"],
                 ["find.12", "sim.cooldown.10"]]:
        ok = _report()
        ok["playbook"][0]["based_on"] = good
        DraftReport.model_validate(ok)
    for bad in [[], ["seg.nth.3plus"], ["sim."], ["unsure.1"],
                ["sim.cap_per_day.2.delta"],      # a field of the sim, not the sim
                ["sim.stop_size.4"],              # not a rule kind
                ["sim.cap_per_day"],              # a parameterised kind needs its parameter
                ["sim.no_size_up_after_loss.1"],  # a kind without one takes none
                ["find.1.impact"], ["find.0"], ["target.win_rate"]]:
        b = _report()
        b["playbook"][0]["based_on"] = bad
        with pytest.raises(ValidationError):
            DraftReport.model_validate(b)


def _rule_errors(rule: dict) -> list[dict]:
    bad = _report()
    bad["playbook"][0]["rule"] = rule
    with pytest.raises(ValidationError) as exc:
        DraftReport.model_validate(bad)
    return exc.value.errors()


def test_rule_is_rulespec():
    r = DraftReport.model_validate(_report())
    assert isinstance(r.playbook[0].rule, CapPerDay)
    assert isinstance(r.playbook[1].rule, SkipWindow)
    # an unknown kind fails on the discriminator itself, at the rule
    errs = _rule_errors({"kind": "stop_size", "points": 4})
    assert [(e["type"], e["loc"]) for e in errs] == [("union_tag_invalid", ("playbook", 0, "rule"))]
    assert "stop_size" in errs[0]["msg"]
    # a known kind with the wrong shape fails inside that kind's model only
    errs = _rule_errors({"kind": "cap_per_day", "minutes": 5})
    assert sorted((e["type"], e["loc"]) for e in errs) == [
        ("extra_forbidden", ("playbook", 0, "rule", "cap_per_day", "minutes")),
        ("missing", ("playbook", 0, "rule", "cap_per_day", "n")),
    ]
    # no tag at all
    errs = _rule_errors({"n": 2})
    assert [(e["type"], e["loc"]) for e in errs] == [("union_tag_not_found", ("playbook", 0, "rule"))]


def test_extra_keys_forbidden():
    with pytest.raises(ValidationError):
        DraftReport.model_validate(_report(summary="extra"))
    f = _finding(1) | {"dollars": "{core.net}"}
    with pytest.raises(ValidationError):
        DraftReport.model_validate(_report(findings=[f]))


def test_string_limits():
    with pytest.raises(ValidationError):
        DraftReport.model_validate(_report(headline=""))
    with pytest.raises(ValidationError):
        DraftReport.model_validate(_report(headline="x" * 601))
    DraftReport.model_validate(_report(headline="x" * 600))


@pytest.mark.parametrize("field,limit", [("playbook", 5), ("next_100", 6), ("not_sure_yet", 5),
                                         ("where_you_stand", 12)])
def test_list_caps(field, limit):
    item = _report()[field][0]
    DraftReport.model_validate(_report(**{field: [item] * limit}))
    with pytest.raises(ValidationError):
        DraftReport.model_validate(_report(**{field: [item] * (limit + 1)}))


def test_empty_sections_allowed_at_schema_level():
    DraftReport.model_validate(_report(findings=[], playbook=[], next_100=[], not_sure_yet=[]))


def test_full_report_round_trips_through_json():
    r = DraftReport.model_validate(_report())
    again = DraftReport.model_validate_json(r.model_dump_json())
    assert again == r
    assert DraftReport.model_validate_json(json.dumps(_report())) == r


# --- structured outputs (Task 17, routed from the Task 14 review) -------------

# Keywords the API's structured outputs accept (claude-api skill, "JSON Schema
# Limitations"); everything else must be gone from the schema sent to the API.
_SO_KEYWORDS = {"$defs", "$ref", "type", "properties", "required", "additionalProperties", "items",
                "anyOf", "allOf", "enum", "const", "format", "minItems", "description", "title"}


def _walk(node, path="#"):
    if isinstance(node, dict):
        yield path, node
        for k, v in node.items():
            if k in ("properties", "$defs"):
                for name, sub in v.items():
                    yield from _walk(sub, f"{path}/{k}/{name}")
            else:
                yield from _walk(v, f"{path}/{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _walk(v, f"{path}/{i}")


def _schema_nodes(schema):
    """Schema nodes only: skips the property-name maps themselves."""
    for path, node in _walk(schema):
        if path.endswith("/properties") or path.endswith("/$defs"):
            continue
        yield path, node


def test_json_schema_is_structured_outputs_compatible():
    schema = draft_report_json_schema()
    text = json.dumps(schema)
    assert '"oneOf"' not in text and '"discriminator"' not in text and '"mapping"' not in text
    objects = 0
    for path, node in _schema_nodes(schema):
        assert set(node) <= _SO_KEYWORDS, (path, set(node) - _SO_KEYWORDS)
        if node.get("type") == "object" or "properties" in node:
            objects += 1
            assert node.get("additionalProperties") is False, path
            assert set(node.get("required", [])) == set(node.get("properties", {})), path
        if "minItems" in node:
            assert node["minItems"] in (0, 1), path
        if "format" in node:
            assert node["format"] in {"date-time", "time", "date", "duration", "email", "hostname",
                                      "uri", "ipv4", "ipv6", "uuid"}, path
    # DraftReport, its four item models and all six rule kinds
    assert objects >= 11
    # every rule kind is an anyOf branch whose kind is a required const
    rule = schema["$defs"]["DraftRule"]["properties"]["rule"]
    kinds = set()
    for branch in rule["anyOf"]:
        target = schema["$defs"][branch["$ref"].split("/")[-1]]
        assert "kind" in target["required"]
        kinds.add(target["properties"]["kind"]["const"])
    assert kinds == {"cap_per_day", "daily_stop", "skip_window", "no_size_up_after_loss",
                     "cooldown", "max_size", "exit_at_plan"}


def test_json_schema_keeps_dropped_constraints_as_description():
    # Constraints the API can't enforce stay visible to the model; DraftReport still enforces them.
    schema = draft_report_json_schema()
    finding = schema["$defs"]["DraftFinding"]["properties"]
    assert "find" in finding["finding_id"]["description"] and "pattern" in finding["finding_id"]["description"]
    assert "600" in finding["title"]["description"]
    assert "12" in schema["properties"]["where_you_stand"]["description"]
    assert schema["properties"]["where_you_stand"]["minItems"] == 1


def test_model_output_shape_validates_with_every_key_present():
    # every property required: the model always writes kind, which DraftReport accepts
    r = _report()
    r["playbook"][0]["rule"] = {"kind": "cap_per_day", "n": 2}
    r["playbook"].append({"rule": {"kind": "no_size_up_after_loss"}, "why": "x",
                          "based_on": ["sim.no_size_up_after_loss"]})
    assert DraftReport.model_validate_json(json.dumps(r)).playbook[2].rule.kind == "no_size_up_after_loss"


def test_json_schema_is_a_fixed_point_of_the_sdk_transform():
    # The SDK's own structured-outputs transform changes nothing: nothing in it is unsupported.
    anthropic = pytest.importorskip("anthropic")
    schema = draft_report_json_schema()
    assert anthropic.transform_schema(schema) == schema


# --- phase 2 final review C1: the unsigned ref form {field.id|abs} ------------

def test_abs_modifier_is_a_ref():
    text = "It cost you {find.1.impact|abs}; net {core.net}."
    assert extract_refs(text) == ["find.1.impact", "core.net"]
    assert extract_ref_tokens(text) == ["find.1.impact", "core.net"]
    assert REF_PATTERN.search("{find.1.impact|abs}").group(1) == "find.1.impact"
    assert DraftReport.model_validate(_report(headline=text)).headline == text
    # a non-id with the modifier is still a token for the checker's unknown_ref
    assert extract_ref_tokens("lost {5.0|abs}") == ["5.0"]


@pytest.mark.parametrize("bad", [
    "lost {core.net|neg}",     # only |abs
    "lost {core.net|ABS}",
    "lost {core.net|abs|abs}",
    "lost {core.net| abs}",
    "lost {core.net|}",
    "lost {|abs}",
    "lost {core.net}|abs}",
])
def test_only_the_abs_modifier_is_accepted(bad):
    with pytest.raises(ValidationError):
        DraftReport.model_validate(_report(headline=bad))
