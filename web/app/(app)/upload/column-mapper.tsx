"use client";

import { useState, useTransition } from "react";
import {
  COLUMN_LABELS,
  OPTIONAL_COLUMNS,
  REQUIRED_COLUMNS,
  TIMESTAMP_FORMATS,
  type ColumnField,
  type ColumnMapErrors,
} from "@/lib/upload";
import { saveColumnMap, type SavedMap } from "./actions";

/** Shown when no parser recognises the file: map its columns, save the mapping, preview with it. */
export function ColumnMapper(props: {
  header: string[];
  fits: SavedMap[];
  disabled: boolean;
  onUseSaved: (id: string) => void;
  onSaved: (map: SavedMap) => void;
}) {
  const [errors, setErrors] = useState<ColumnMapErrors>({});
  const [pending, startTransition] = useTransition();
  const errorCount = Object.keys(errors).length;
  const fieldError = (k: keyof ColumnMapErrors) =>
    errors[k] ? (
      <span id={`map-${k}-error`} className="error">
        {errors[k]}
      </span>
    ) : null;

  const columnSelect = (field: ColumnField, required: boolean) => (
    <div className="field" key={field}>
      <label htmlFor={`map-${field}`}>{COLUMN_LABELS[field]}</label>
      <select
        id={`map-${field}`}
        name={field}
        defaultValue=""
        aria-invalid={errors[field] ? true : undefined}
        aria-describedby={errors[field] ? `map-${field}-error` : undefined}
      >
        <option value="">{required ? "Choose a column" : "Not in this file"}</option>
        {props.header.map((h) => (
          <option key={h} value={h}>
            {h}
          </option>
        ))}
      </select>
      {fieldError(field)}
    </div>
  );

  return (
    <section aria-label="Column mapper">
      <h2>Map your columns</h2>
      <p>We don&apos;t recognise this export yet. Tell us which column holds what; we&apos;ll remember it for next time.</p>

      {props.fits.length > 0 && (
        <div className="actions">
          <span>Use a saved mapping:</span>
          {props.fits.map((m) => (
            <button key={m.id} type="button" disabled={props.disabled || pending} onClick={() => props.onUseSaved(m.id)}>
              {m.name}
            </button>
          ))}
        </div>
      )}

      <form
        aria-label="Column mapping"
        noValidate
        onSubmit={(e) => {
          e.preventDefault();
          const fd = new FormData(e.currentTarget);
          fd.set("header", JSON.stringify(props.header));
          startTransition(async () => {
            const res = await saveColumnMap(fd);
            if (res.status === "invalid") setErrors(res.errors);
            else {
              setErrors({});
              props.onSaved(res.map);
            }
          });
        }}
      >
        <fieldset disabled={props.disabled || pending}>
          <legend>Columns</legend>
          {errorCount > 0 && (
            <div role="alert" className="error">
              {errors.form ?? `Please fix ${errorCount === 1 ? "this field" : "these fields"}.`}
            </div>
          )}
          {REQUIRED_COLUMNS.map((f) => columnSelect(f, true))}
          {OPTIONAL_COLUMNS.map((f) => columnSelect(f, false))}

          <div className="field">
            <label htmlFor="map-timestamp_format">Time format</label>
            <span id="map-timestamp_format-hint" className="hint">
              How the time column is written, in % codes: %m/%d/%Y %H:%M:%S reads 03/02/2026 09:35:10.
            </span>
            <input
              id="map-timestamp_format"
              name="timestamp_format"
              list="map-timestamp-formats"
              defaultValue={TIMESTAMP_FORMATS[0]}
              aria-invalid={errors.timestamp_format ? true : undefined}
              aria-describedby="map-timestamp_format-hint"
            />
            <datalist id="map-timestamp-formats">
              {TIMESTAMP_FORMATS.map((f) => (
                <option key={f} value={f} />
              ))}
            </datalist>
            {fieldError("timestamp_format")}
          </div>

          <div className="field">
            <label htmlFor="map-buy_values">Buy words</label>
            <span id="map-buy_values-hint" className="hint">
              What the side column says for a buy, e.g. Buy or BOT. Separate several with commas.
            </span>
            <input id="map-buy_values" name="buy_values" aria-describedby="map-buy_values-hint" />
            {fieldError("buy_values")}
          </div>
          <div className="field">
            <label htmlFor="map-sell_values">Sell words</label>
            <span id="map-sell_values-hint" className="hint">
              What it says for a sell, e.g. Sell or SLD.
            </span>
            <input id="map-sell_values" name="sell_values" aria-describedby="map-sell_values-hint" />
            {fieldError("sell_values")}
          </div>

          <div className="field">
            <label htmlFor="map-name">Mapping name</label>
            <input id="map-name" name="name" maxLength={60} placeholder="e.g. My broker" />
            {fieldError("name")}
          </div>

          <div className="actions">
            <button type="submit">Save mapping and preview</button>
          </div>
        </fieldset>
      </form>
    </section>
  );
}
