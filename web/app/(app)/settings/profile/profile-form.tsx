"use client";

import { useActionState } from "react";
import { PLATFORMS, PLATFORM_LABELS, type ProfileErrors } from "@/lib/profile";
import { updateProfile } from "./actions";

type Values = { tz: string; platform: string; defaultCommissionPerSide: string };

export function ProfileForm({ timeZones, values: saved }: { timeZones: string[]; values: Values }) {
  const [state, formAction, pending] = useActionState(updateProfile, {});
  const values: Values = { ...saved, ...state.values };
  const errors: ProfileErrors = state.errors ?? {};
  const errorKeys = (Object.keys(errors) as (keyof ProfileErrors)[]).filter((k) => k !== "form");
  const described = (name: keyof ProfileErrors, hint?: boolean) =>
    [errors[name] ? `${name}-error` : null, hint ? `${name}-hint` : null].filter(Boolean).join(" ") || undefined;
  const fieldError = (name: keyof ProfileErrors) =>
    errors[name] ? (
      <span id={`${name}-error`} className="error">
        {errors[name]}
      </span>
    ) : null;

  return (
    <form action={formAction} aria-label="Profile" noValidate>
      {/* Remount the fields on each answer: React resets a form after its action, and a
          <select> would otherwise snap back to its first defaultValue, losing what was typed. */}
      <fieldset key={JSON.stringify(state.values ?? state.savedAt ?? null)} disabled={pending}>
        <legend>Profile</legend>

        {errorKeys.length > 0 && (
          <div role="alert" className="error">
            {errors.form ?? `Please fix ${errorKeys.length === 1 ? "this field" : "these fields"}:`}
            <ul>
              {errorKeys.map((k) => (
                <li key={k}>{errors[k]}</li>
              ))}
            </ul>
          </div>
        )}

        <div className="field">
          <label htmlFor="tz">Time zone</label>
          <span id="tz-hint" className="hint">
            Where you trade from. Reports show times in US Eastern, the market&apos;s clock.
          </span>
          <select
            id="tz"
            name="tz"
            defaultValue={values.tz}
            aria-invalid={errors.tz ? true : undefined}
            aria-describedby={described("tz", true)}
          >
            {timeZones.map((z) => (
              <option key={z} value={z}>
                {z.replaceAll("_", " ")}
              </option>
            ))}
          </select>
          {fieldError("tz")}
        </div>

        <div className="field">
          <label htmlFor="platform">Broker / platform</label>
          <select
            id="platform"
            name="platform"
            defaultValue={values.platform}
            aria-invalid={errors.platform ? true : undefined}
            aria-describedby={described("platform")}
          >
            <option value="">Not set</option>
            {PLATFORMS.map((p) => (
              <option key={p} value={p}>
                {PLATFORM_LABELS[p]}
              </option>
            ))}
          </select>
          {fieldError("platform")}
        </div>

        <div className="field">
          <label htmlFor="defaultCommissionPerSide">Default commission per side</label>
          <span id="defaultCommissionPerSide-hint" className="hint">
            Dollars per contract, each way, e.g. 0.35. Filled in for each new account; you can change it per account.
          </span>
          <input
            id="defaultCommissionPerSide"
            name="defaultCommissionPerSide"
            inputMode="decimal"
            defaultValue={values.defaultCommissionPerSide}
            aria-invalid={errors.defaultCommissionPerSide ? true : undefined}
            aria-describedby={described("defaultCommissionPerSide", true)}
          />
          {fieldError("defaultCommissionPerSide")}
        </div>

        <div className="actions">
          <button type="submit">Save profile</button>
          <span role="status">{state.saved ? "Saved" : ""}</span>
        </div>
      </fieldset>
    </form>
  );
}
