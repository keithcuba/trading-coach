"use client";

import { startTransition, useActionState, useState } from "react";
import { CONTRACT_SPECS } from "@/lib/contract-specs";
import { previewRows, type RiskBasis, type RiskErrors } from "@/lib/risk";
import { updateRisk } from "./actions";

type Values = { basis: RiskBasis; riskPerTradeUsd: string; statedStopPts: string; rewardR: string };

const BASES: { value: RiskBasis; label: string; hint: string }[] = [
  { value: "usd", label: "Dollars per trade", hint: "The same dollars at any size: more contracts, tighter stop." },
  { value: "points", label: "Points", hint: "The same stop at any size: more contracts, more dollars. Best if you trade one market." },
];
const REWARDS = ["1", "2", "3", "4", "5"];

export function RiskForm({ saved }: { saved: Values }) {
  const [state, formAction, pending] = useActionState(updateRisk, {});
  // Controlled, so the preview follows the typing and React's form reset doesn't clear it.
  const [values, setValues] = useState(saved);
  const [root, setRoot] = useState("ES");
  const [touched, setTouched] = useState(false);
  const errors: RiskErrors = state.errors ?? {};
  const set = (patch: Partial<Values>) => {
    setTouched(true);
    setValues((v) => ({ ...v, ...patch }));
  };

  const field = values.basis === "usd" ? "riskPerTradeUsd" : "statedStopPts";
  const rows = previewRows({ basis: values.basis, amount: values[field], rewardR: values.rewardR }, root);
  const describe = (name: "riskPerTradeUsd" | "statedStopPts" | "rewardR") =>
    [errors[name] && `${name}-error`, `${name}-hint`].filter(Boolean).join(" ");
  const fieldError = (name: keyof RiskErrors) =>
    errors[name] && (
      <span id={`${name}-error`} className="error" role="alert">
        {errors[name]}
      </span>
    );

  return (
    <form
      aria-label="Risk plan"
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        const data = new FormData(e.currentTarget);
        setTouched(false);
        startTransition(() => formAction(data));
      }}
    >
      <p className="hint">
        A change applies to your next report. A plan you already adopted keeps the risk it started with until you adopt a new
        one.
      </p>
      <fieldset>
        <legend>How do you set your risk?</legend>
        {BASES.map((b) => (
          <div key={b.value} className="choice">
            <input
              type="radio"
              id={`basis-${b.value}`}
              name="basis"
              value={b.value}
              checked={values.basis === b.value}
              onChange={() => set({ basis: b.value })}
              aria-describedby={`basis-${b.value}-hint`}
            />
            <label htmlFor={`basis-${b.value}`}>{b.label}</label>
            <span id={`basis-${b.value}-hint`} className="hint">
              {b.hint}
            </span>
          </div>
        ))}
        {fieldError("basis")}

        <div className="field">
          <label htmlFor={field}>{values.basis === "usd" ? "Risk per trade ($)" : "Stop (points)"}</label>
          <span id={`${field}-hint`} className="hint">
            {values.basis === "usd"
              ? "The most you plan to lose on a trade, all contracts together, e.g. 200."
              : "How far your stop is from your entry, e.g. 4. The same number is used on every market: 4 points is $200 on ES but $4,000 on CL. If you trade more than one, set dollars instead."}
          </span>
          <input
            key={field}
            id={field}
            name={field}
            inputMode="decimal"
            value={values[field]}
            onChange={(e) => set({ [field]: e.target.value })}
            aria-invalid={errors[field] ? true : undefined}
            aria-describedby={describe(field)}
          />
          {fieldError(field)}
        </div>

        <div className="field">
          <label htmlFor="rewardR">Target (R)</label>
          <span id="rewardR-hint" className="hint">
            How many times your risk you trade for. Pick one or type your own, e.g. 1.5.
          </span>
          <div className="actions">
            {REWARDS.map((r) => (
              <button key={r} type="button" aria-pressed={values.rewardR === r} onClick={() => set({ rewardR: r })}>
                {r}R
              </button>
            ))}
            <input
              id="rewardR"
              name="rewardR"
              inputMode="decimal"
              size={5}
              value={values.rewardR}
              onChange={(e) => set({ rewardR: e.target.value })}
              aria-invalid={errors.rewardR ? true : undefined}
              aria-describedby={describe("rewardR")}
            />
          </div>
          {fieldError("rewardR")}
        </div>

        <div className="actions">
          <button type="submit" disabled={pending}>
            Save risk plan
          </button>
          <span role="status">
            {state.savedAt && !touched && !pending
              ? state.cleared
                ? "Saved with no risk set. Your next report will estimate 1R from your record."
                : "Saved. Your next report will use it."
              : ""}
          </span>
        </div>
      </fieldset>

      <section aria-labelledby="risk-preview">
        <h2 id="risk-preview">What that means</h2>
        <div className="field">
          <label htmlFor="root">Contract</label>
          <select id="root" value={root} onChange={(e) => setRoot(e.target.value)}>
            {Object.keys(CONTRACT_SPECS).map((r) => (
              <option key={r}>{r}</option>
            ))}
          </select>
        </div>
        {rows ? (
          <>
            <table className="targets" aria-label={`Your plan on ${root}`}>
              <thead>
                <tr>
                  <th scope="col">Contracts</th>
                  <th scope="col">Stop</th>
                  <th scope="col">At risk</th>
                  <th scope="col">Target</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => (
                  <tr key={r.contracts}>
                    <th scope="row">{r.contracts}</th>
                    {r.stopPts === "0" ? (
                      <td colSpan={3}>Less than a tick: your risk is too small for this size.</td>
                    ) : (
                      <>
                        <td>{r.stopPts} pt</td>
                        <td>{r.riskUsd}</td>
                        <td>{r.targetPts === null ? "Not set" : `${r.targetPts} pt (${r.targetUsd})`}</td>
                      </>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="hint">
              Before commissions.{" "}
              {values.basis === "usd" && "Stops are rounded down to a tick, so they never risk more than your amount."}
            </p>
          </>
        ) : (
          <p>Enter your risk to see the stop and target for each size.</p>
        )}
      </section>
    </form>
  );
}
