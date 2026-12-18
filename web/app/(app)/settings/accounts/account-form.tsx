"use client";

import { useActionState, useEffect, useRef } from "react";
import {
  ACCOUNT_KINDS,
  ACCOUNT_KIND_LABELS,
  DRAWDOWN_TYPES,
  DRAWDOWN_TYPE_LABELS,
  type FieldErrors,
} from "@/lib/accounts";
import type { AccountFormState } from "./actions";

type Values = {
  externalName: string;
  kind: string;
  commissionPerSide: string;
  drawdownLimit: string;
  drawdownType: string;
};

const EMPTY: Values = { externalName: "", kind: "live", commissionPerSide: "", drawdownLimit: "", drawdownType: "" };

export function AccountForm(props: {
  label: string;
  idPrefix: string;
  submitLabel: string;
  action: (prev: AccountFormState, formData: FormData) => Promise<AccountFormState>;
  onDelete?: () => Promise<void>;
  values?: Values;
  resetOnSave?: boolean;
  /** Prefills the commission of a new account (the trader's profile default). */
  defaultCommission?: string;
}) {
  const { label, idPrefix, submitLabel, action, onDelete, resetOnSave, defaultCommission = "" } = props;
  const [state, formAction, pending] = useActionState(action, {});
  const values: Values = { ...(props.values ?? { ...EMPTY, commissionPerSide: defaultCommission }), ...state.values };
  const formRef = useRef<HTMLFormElement>(null);
  const errors: FieldErrors = state.errors ?? {};
  const errorCount = Object.keys(errors).length;

  useEffect(() => {
    if (resetOnSave && state.saved) formRef.current?.reset();
  }, [resetOnSave, state.saved, state.savedAt]);

  const id = (name: string) => `${idPrefix}-${name}`;
  const described = (name: keyof FieldErrors, hint?: string) =>
    [errors[name] ? id(`${name}-error`) : null, hint ? id(`${name}-hint`) : null].filter(Boolean).join(" ") || undefined;
  const fieldError = (name: keyof FieldErrors) =>
    errors[name] ? (
      <span id={id(`${name}-error`)} className="error">
        {errors[name]}
      </span>
    ) : null;

  return (
    <form ref={formRef} action={formAction} aria-label={label} noValidate>
      {/* Remount the fields on each answer: React resets a form after its action, and a
          <select> would otherwise snap back to its first defaultValue, losing what was typed. */}
      <fieldset key={JSON.stringify(state.values ?? state.savedAt ?? null)} disabled={pending}>
        <legend>{label}</legend>

        {errorCount > 0 && (
          <div role="alert" className="error">
            {errors.form ?? `Please fix ${errorCount === 1 ? "this field" : "these fields"}:`}
            <ul>
              {(Object.keys(errors) as (keyof FieldErrors)[])
                .filter((k) => k !== "form")
                .map((k) => (
                  <li key={k}>{errors[k]}</li>
                ))}
            </ul>
          </div>
        )}

        <div className="field">
          <label htmlFor={id("externalName")}>Account name</label>
          <input
            id={id("externalName")}
            name="externalName"
            defaultValue={values.externalName}
            required
            maxLength={100}
            aria-invalid={errors.externalName ? true : undefined}
            aria-describedby={described("externalName")}
          />
          {fieldError("externalName")}
        </div>

        <div className="field">
          <label htmlFor={id("kind")}>Type</label>
          <select id={id("kind")} name="kind" defaultValue={values.kind} aria-describedby={described("kind")}>
            {ACCOUNT_KINDS.map((k) => (
              <option key={k} value={k}>
                {ACCOUNT_KIND_LABELS[k]}
              </option>
            ))}
          </select>
          {fieldError("kind")}
        </div>

        <div className="field">
          <label htmlFor={id("commissionPerSide")}>Commission per side</label>
          <span id={id("commissionPerSide-hint")} className="hint">
            Dollars per contract, each way, e.g. 0.35. Used only when your export doesn&apos;t include commissions.
          </span>
          <input
            id={id("commissionPerSide")}
            name="commissionPerSide"
            inputMode="decimal"
            defaultValue={values.commissionPerSide}
            required
            aria-invalid={errors.commissionPerSide ? true : undefined}
            aria-describedby={described("commissionPerSide", "hint")}
          />
          {fieldError("commissionPerSide")}
        </div>

        <div className="field">
          <label htmlFor={id("drawdownLimit")}>Drawdown limit</label>
          <span id={id("drawdownLimit-hint")} className="hint">
            Dollars, for prop accounts. Leave blank if there is none.
          </span>
          <input
            id={id("drawdownLimit")}
            name="drawdownLimit"
            inputMode="decimal"
            defaultValue={values.drawdownLimit}
            aria-invalid={errors.drawdownLimit ? true : undefined}
            aria-describedby={described("drawdownLimit", "hint")}
          />
          {fieldError("drawdownLimit")}
        </div>

        <div className="field">
          <label htmlFor={id("drawdownType")}>Drawdown type</label>
          <select
            id={id("drawdownType")}
            name="drawdownType"
            defaultValue={values.drawdownType}
            aria-invalid={errors.drawdownType ? true : undefined}
            aria-describedby={described("drawdownType")}
          >
            <option value="">None</option>
            {DRAWDOWN_TYPES.map((t) => (
              <option key={t} value={t}>
                {DRAWDOWN_TYPE_LABELS[t]}
              </option>
            ))}
          </select>
          {fieldError("drawdownType")}
        </div>

        <div className="actions">
          <button type="submit">{submitLabel}</button>
          {onDelete && (
            <button
              type="submit"
              formAction={onDelete}
              formNoValidate
              onClick={(e) => {
                const ok = window.confirm(
                  `Delete ${values.externalName}? Any fills uploaded for this account are deleted too.`,
                );
                if (!ok) e.preventDefault();
              }}
            >
              Delete<span className="visually-hidden"> {values.externalName}</span>
            </button>
          )}
          <span role="status">{state.saved && !resetOnSave ? "Saved" : ""}</span>
        </div>
      </fieldset>
    </form>
  );
}
