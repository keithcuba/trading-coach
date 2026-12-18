"use client";

import { useState } from "react";

/**
 * "Adopt" a playbook rule. UI only for now.
 *
 * TODO(Task 24): store adoption. Replace the body of handleAdoptChange with a
 * server action that records (report, rule) as adopted for the trader's
 * current plan (plans table) and reflects the stored state on load.
 */
export function AdoptCheckbox({ reportId, ruleId, label }: { reportId: string; ruleId: string; label: string }) {
  const [adopted, setAdopted] = useState(false);
  const id = `adopt-${ruleId.replace(/[^A-Za-z0-9_-]/g, "_")}`;

  // Task 24 hook: called with the new state whenever the trader ticks or unticks a rule.
  function handleAdoptChange(next: boolean) {
    void reportId; // Task 24 will send { reportId, ruleId, adopted: next } to a server action.
    setAdopted(next);
  }

  return (
    <span className="adopt">
      <input
        type="checkbox"
        id={id}
        className="no-print"
        checked={adopted}
        onChange={(e) => handleAdoptChange(e.target.checked)}
        aria-label={`Adopt: ${label}`}
      />
      <label htmlFor={id}>
        <strong>{label}</strong>
      </label>
    </span>
  );
}
