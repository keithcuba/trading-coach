"use client";

import Link from "next/link";
import { startTransition, useActionState, useState, type FormEvent } from "react";
import { adoptRulesAction, type AdoptState } from "./actions";

export const ADOPT_FORM_ID = "adopt-form";

/**
 * The adopt form. The playbook's Adopt checkboxes join it through the HTML
 * `form` attribute (components/report/adopt-context.tsx). When a plan already
 * exists the action answers "confirm": the trader must press "Start a new
 * cycle" (which submits the same ticks plus confirmReplaces) before anything
 * is stored.
 */
export function AdoptPanel({ reportId }: { reportId: string }) {
  const [state, adopt, pending] = useActionState<AdoptState, FormData>(adoptRulesAction.bind(null, reportId), {});
  // Hides the confirm step after Cancel until the next answer from the action.
  const [dismissed, setDismissed] = useState<AdoptState | null>(null);
  const confirming = state.status === "confirm" && dismissed !== state;

  // Submitted by hand rather than through `action`: a form action resets the
  // form afterwards, which would untick the trader's choices between the
  // "confirm" answer and the confirmation itself.
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const submitter = (e.nativeEvent as SubmitEvent).submitter;
    const data = new FormData(e.currentTarget, submitter);
    startTransition(() => adopt(data));
  }

  return (
    <section aria-labelledby="adopt" className="no-print">
      <h2 id="adopt">Adopt rules</h2>
      <p className="hint">
        Tick the playbook rules you want to follow, then adopt them. They become your plan, together with this
        report&apos;s next-100 targets, and your cycle starts with your next trade.
      </p>
      <form id={ADOPT_FORM_ID} onSubmit={submit} aria-label="Adopt rules">
        {!confirming && (
          <button type="submit" disabled={pending}>
            Adopt selected rules
          </button>
        )}
        {confirming && state.replaces && (
          <div role="alertdialog" aria-labelledby="adopt-confirm-title" className="confirm">
            <p id="adopt-confirm-title">
              <strong>Start a new cycle?</strong>
            </p>
            <p>
              You already follow a plan (cycle {state.replaces.cycleNo}, adopted {state.replaces.adoptedOn}). Adopting
              these rules ends that cycle and starts cycle {state.replaces.cycleNo + 1} with your next trade.
            </p>
            <p className="actions">
              <button type="submit" name="confirmReplaces" value={state.replaces.cycleNo} disabled={pending}>
                Start a new cycle
              </button>
              <button type="button" onClick={() => setDismissed(state)}>
                Cancel
              </button>
            </p>
          </div>
        )}
      </form>
      {state.status === "error" && (
        <p role="alert" className="error">
          {state.error}
        </p>
      )}
      {state.status === "adopted" && (
        <p role="status">
          Adopted. These rules are your plan for cycle {state.cycleNo}. <Link href="/dashboard">See your progress</Link>{" "}
          after your next upload.
        </p>
      )}
    </section>
  );
}
