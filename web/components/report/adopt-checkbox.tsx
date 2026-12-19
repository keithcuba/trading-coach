"use client";

import { useState } from "react";
import { useAdopt } from "./adopt-context";
import { Amounts } from "./amounts";

/**
 * "Adopt" a playbook rule. Inside an AdoptProvider the checkbox belongs to the
 * adopt form (name "rule", value = the RuleSpec id) and starts checked when the
 * rule is in the current plan adopted from this report. The form's submit
 * stores the plan (lib/plans.ts); ticking alone stores nothing.
 */
export function AdoptCheckbox({ reportId, ruleId, label }: { reportId: string; ruleId: string; label: string }) {
  const adopt = useAdopt();
  const [adopted, setAdopted] = useState(() => adopt?.adopted.includes(ruleId) ?? false);
  const id = `adopt-${ruleId.replace(/[^A-Za-z0-9_-]/g, "_")}`;

  return (
    <span className="adopt" data-report={reportId}>
      <input
        type="checkbox"
        id={id}
        className="no-print"
        name="rule"
        value={ruleId}
        form={adopt?.formId}
        checked={adopted}
        onChange={(e) => setAdopted(e.target.checked)}
        aria-label={`Adopt: ${label}`}
      />
      <label htmlFor={id}>
        <strong>
          <Amounts text={label} />
        </strong>
      </label>
    </span>
  );
}
