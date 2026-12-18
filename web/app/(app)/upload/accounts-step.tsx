"use client";

import { ACCOUNT_KINDS, ACCOUNT_KIND_LABELS, DRAWDOWN_TYPES, DRAWDOWN_TYPE_LABELS } from "@/lib/accounts";
import type { AnalyzeState } from "./actions";

type State = Extract<AnalyzeState, { status: "needs_accounts" }>;

/** The needs_accounts answer: one small form per account the trader hasn't added yet. */
export function AccountsStep(props: { state: State; disabled: boolean; onSubmit: (fd: FormData) => void }) {
  const { state } = props;
  const anyErrors = state.errors && Object.keys(state.errors).length > 0;

  return (
    <section aria-label="New accounts">
      <h2>New accounts</h2>
      <p>
        {state.accounts.length === 1 ? "This account isn't" : "These accounts aren't"} in your settings yet. Tell us
        what kind {state.accounts.length === 1 ? "it is" : "they are"}, then we&apos;ll analyze the upload.
      </p>
      <form
        aria-label="New accounts"
        noValidate
        onSubmit={(e) => {
          e.preventDefault();
          props.onSubmit(new FormData(e.currentTarget));
        }}
      >
        {anyErrors && (
          <div role="alert" className="error">
            Please fix the fields marked below.
          </div>
        )}
        <input type="hidden" name="accounts.count" value={state.accounts.length} />
        {state.accounts.map((name, i) => {
          const v = state.values?.[name];
          const errs = state.errors?.[name] ?? {};
          const id = (k: string) => `acct-new-${i}-${k}`;
          const field = (k: string) => `accounts.${i}.${k}`;
          const err = (k: keyof typeof errs) =>
            errs[k] ? (
              <span id={id(`${k}-error`)} className="error">
                {errs[k]}
              </span>
            ) : null;
          return (
            <fieldset key={name} disabled={props.disabled}>
              <legend>{name}</legend>
              <input type="hidden" name={field("externalName")} value={name} />
              {err("externalName")}
              <div className="field">
                <label htmlFor={id("kind")}>Type</label>
                <select id={id("kind")} name={field("kind")} defaultValue={v?.kind || "live"}>
                  {ACCOUNT_KINDS.map((k) => (
                    <option key={k} value={k}>
                      {ACCOUNT_KIND_LABELS[k]}
                    </option>
                  ))}
                </select>
                {err("kind")}
              </div>
              <div className="field">
                <label htmlFor={id("commissionPerSide")}>Commission per side</label>
                <span id={id("commissionPerSide-hint")} className="hint">
                  Dollars per contract, each way. Used only when your export doesn&apos;t include commissions.
                </span>
                <input
                  id={id("commissionPerSide")}
                  name={field("commissionPerSide")}
                  inputMode="decimal"
                  defaultValue={v?.commissionPerSide ?? state.defaultCommission}
                  aria-invalid={errs.commissionPerSide ? true : undefined}
                  aria-describedby={id("commissionPerSide-hint")}
                />
                {err("commissionPerSide")}
              </div>
              <div className="field">
                <label htmlFor={id("drawdownLimit")}>Drawdown limit</label>
                <span id={id("drawdownLimit-hint")} className="hint">
                  Dollars, for prop accounts. Leave blank if there is none.
                </span>
                <input
                  id={id("drawdownLimit")}
                  name={field("drawdownLimit")}
                  inputMode="decimal"
                  defaultValue={v?.drawdownLimit ?? ""}
                  aria-invalid={errs.drawdownLimit ? true : undefined}
                  aria-describedby={id("drawdownLimit-hint")}
                />
                {err("drawdownLimit")}
              </div>
              <div className="field">
                <label htmlFor={id("drawdownType")}>Drawdown type</label>
                <select
                  id={id("drawdownType")}
                  name={field("drawdownType")}
                  defaultValue={v?.drawdownType ?? ""}
                  aria-invalid={errs.drawdownType ? true : undefined}
                >
                  <option value="">None</option>
                  {DRAWDOWN_TYPES.map((t) => (
                    <option key={t} value={t}>
                      {DRAWDOWN_TYPE_LABELS[t]}
                    </option>
                  ))}
                </select>
                {err("drawdownType")}
              </div>
            </fieldset>
          );
        })}
        <div className="actions">
          <button type="submit" disabled={props.disabled}>
            Save accounts and analyze
          </button>
        </div>
      </form>
    </section>
  );
}
