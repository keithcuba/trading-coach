"use client";

import { zoneFromFile } from "@/lib/upload";
import type { Preview } from "@/lib/worker";

const time = (iso: string) => iso.replace("T", " ").replace(/[+-]\d\d:\d\d$/, " ET");

/** What the worker read from the files, before anything is stored. */
export function PreviewPanel(props: {
  preview: Preview;
  newAccounts: string[];
  timeZones: string[];
  sourceTz: string;
  disabled: boolean;
  onTzChange: (tz: string) => void;
  onConfirm: () => void;
  confirmLabel: string;
  confirmDisabled: boolean;
}) {
  const p = props.preview;
  const zones = props.timeZones.includes(props.sourceTz) ? props.timeZones : [props.sourceTz, ...props.timeZones];
  const unreadable = p.unreadable_rows.reduce((n, f) => n + f.rows.length, 0);
  // Every file carries its own zone (Tradovate's UTC timestamps): the worker ignores source_tz.
  const ownZone = zoneFromFile(p);

  return (
    <section aria-label="Preview">
      <h2>Preview</h2>

      <div className="field">
        <label htmlFor="upload-source-tz">Source time zone</label>
        <span id="upload-source-tz-hint" className="hint">
          {ownZone
            ? "This export carries its own time zone, so there is nothing to choose."
            : <>The time zone your export&apos;s times are written in. Default for this format: {p.default_tz}.</>}
        </span>
        <select
          id="upload-source-tz"
          value={props.sourceTz}
          disabled={props.disabled || ownZone}
          aria-describedby="upload-source-tz-hint"
          onChange={(e) => props.onTzChange(e.target.value)}
        >
          {zones.map((z) => (
            <option key={z} value={z}>
              {z}
            </option>
          ))}
        </select>
      </div>

      {p.tz_warning && (
        <div role="alert" className="error" data-testid="tz-warning">
          {p.tz_warning}
        </div>
      )}

      <dl className="preview">
        <dt>Fills → trades</dt>
        <dd data-testid="fills-trades">
          <span data-testid="n-fills">{p.n_fills}</span> fills → <span data-testid="n-trades">{p.n_trades}</span> trades
        </dd>
        <dt>Date range</dt>
        <dd data-testid="date-range">{p.date_range ? `${p.date_range.from} to ${p.date_range.to}` : "No closed trades"}</dd>
        <dt>First and last fill</dt>
        <dd>
          {time(p.first_fill_at)} – {time(p.last_fill_at)}
        </dd>
        <dt>Contracts</dt>
        <dd data-testid="roots">{p.roots.join(", ")}</dd>
        <dt>Accounts</dt>
        <dd data-testid="accounts">
          {p.accounts.map((a, i) => (
            <span key={a}>
              {i > 0 && ", "}
              {a}
              {props.newAccounts.includes(a) && " (new)"}
            </span>
          ))}
        </dd>
        <dt>Unreadable rows</dt>
        <dd data-testid="unreadable">
          {unreadable === 0
            ? "None"
            : p.unreadable_rows.map((f) => (
                <div key={f.file}>
                  {f.file}: {f.rows.length} {f.rows.length === 1 ? "row" : "rows"} (row {f.rows.slice(0, 20).join(", ")}
                  {f.rows.length > 20 ? ", …" : ""})
                </div>
              ))}
        </dd>
        {p.orders && (
          <>
            <dt>Orders export</dt>
            <dd data-testid="orders">
              <span data-testid="n-orders">{p.orders.n_orders}</span> orders, of which{" "}
              <span data-testid="n-stop-orders">{p.orders.n_stop_orders}</span> stop orders
              {p.orders.unreadable_rows.length > 0 &&
                ` (${p.orders.unreadable_rows.length} unreadable ${p.orders.unreadable_rows.length === 1 ? "row" : "rows"})`}
            </dd>
          </>
        )}
        <dt>Open positions</dt>
        <dd data-testid="open-positions">
          {p.open_positions.length === 0 ? (
            "None"
          ) : (
            <ul>
              {p.open_positions.map((o) => (
                <li key={`${o.account}-${o.root}-${o.expiry}-${o.since}`}>
                  {o.direction} {o.qty} {o.root} {o.expiry} in {o.account}, open since {time(o.since)}
                </li>
              ))}
            </ul>
          )}
        </dd>
      </dl>
      {p.open_positions.length > 0 && (
        <p className="hint">Open positions are left out of the stats until an upload brings the closing fill.</p>
      )}

      {p.warnings.length + (p.orders?.warnings.length ?? 0) > 0 && (
        <>
          <h3>Notes</h3>
          <ul data-testid="warnings">
            {[...p.warnings, ...(p.orders?.warnings ?? [])].map((w, i) => (
              <li key={i}>{w}</li>
            ))}
          </ul>
        </>
      )}

      <div className="actions">
        <button type="button" onClick={props.onConfirm} disabled={props.confirmDisabled}>
          {props.confirmLabel}
        </button>
      </div>
    </section>
  );
}
