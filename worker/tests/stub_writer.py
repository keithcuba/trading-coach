"""A stub coach model for tests and the e2e replay: client.messages.stream(**kw) like
anthropic.Anthropic(), answering every request with a valid draft built from the
request's own llm_view. It writes field refs only, so every number in the report
comes from the engine. No network, no API key; never used in production.

The draft: the core picture, the worst finding that cost money (experienced), the
starter rules and target (level new), any process rule the engine offers
(exit_at_plan), and, when the view has a `cycle` section, a
cycle_review covering every comparison and keeping every plan rule.
"""

from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

from fakes import _Stream, process_rules, reply


def draft_for(view: dict[str, Any]) -> dict[str, Any]:
    fields = view["fields"]
    draft: dict[str, Any] = {
        "headline": "Over this record your net is {core.net}.",
        "where_you_stand": [f for f in ("core.net", "core.win_rate", "core.expectancy") if f in fields],
        "findings": [], "playbook": [], "next_100": [], "not_sure_yet": [],
    }
    if view["starter"]:
        draft["playbook"] = [{"rule": s["rule"], "why": "A fixed starting rule while your record grows.",
                              "based_on": [s["ref"]]} for s in view["starter"]]
        draft["next_100"] = [{"target_id": t["ref"], "why": "Follow the starter rules and build a clean record."}
                             for t in view["targets"]]
    else:
        hurt = [f["ref"] for f in view["findings"] if float(fields[f"{f['ref']}.impact"]["value"]) > 0][:1]
        draft["findings"] = [{"finding_id": r, "title": f"The {{{r}.label}} trades",
                              "evidence": f"They netted {{{r}.net}} over {{{r}.n}} trades.",
                              "cost": f"{r}.impact", "confidence_from": f"{r}.confidence"} for r in hurt]
    draft["playbook"] += process_rules(view)
    cycle = view.get("cycle")
    if cycle:
        changes = []
        for c in cycle["comparisons"]:
            refs = [f"{{{c['ref']}.{x}}}" for x in ("before", "after") if f"{c['ref']}.{x}" in fields]
            changes.append({"comparison_id": c["ref"],
                            "note": ("From " + " to ".join(refs) + " this cycle.") if refs else "No measure yet."})
        exp = "cycle.cmp.expectancy"
        summary = (f"This cycle your net per trade moved from {{{exp}.before}} to {{{exp}.after}}."
                   if f"{exp}.before" in fields and f"{exp}.after" in fields else "This cycle is complete.")
        draft["cycle_review"] = {
            "summary": summary,
            "changes": changes,
            "rules": [{"rule_ref": r["ref"], "decision": "keep",
                       "why": f"You kept it on {{{r['ref']}.days_kept}} of {{{r['ref']}.days_total}} days."}
                      for r in cycle["rules"]],
        }
    return draft


class StubWriter:
    """Records each request; answers with draft_for(the request's llm_view)."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.messages = self

    def stream(self, **kwargs: Any) -> _Stream:
        self.requests.append(deepcopy(kwargs))
        view = json.loads(kwargs["messages"][0]["content"][0]["text"])
        return _Stream(reply(draft_for(view)))
