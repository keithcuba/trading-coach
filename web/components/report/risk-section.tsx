/**
 * The trader's own risk plan against their record (coach_engine.risk). Every value is
 * a display string the engine wrote; only the labels are fixed here.
 */
import { Amounts } from "./amounts";
import { RISK_BASIS_TEXT, statLabel } from "@/lib/report-labels";
import type { RiskReview } from "@/lib/report-types";

function Stats({ stats }: { stats: RiskReview["plan"] }) {
  return (
    <dl className="stats">
      {stats.map((s) => (
        <div key={s.field_id}>
          <dt>{statLabel(s.field_id)}</dt>
          <dd>
            <Amounts text={s.display} />
          </dd>
        </div>
      ))}
    </dl>
  );
}

export function RiskSection({ risk }: { risk: RiskReview }) {
  const hasTarget = risk.sizes.some((s) => s.target != null);
  return (
    <>
      <p>{RISK_BASIS_TEXT[risk.basis] ?? ""}</p>
      <Stats stats={risk.plan} />
      <h3>How your trades compare</h3>
      <Stats stats={risk.results} />
      <p className="hint">
        R is after costs. Targets{risk.basis === "record" ? " are" : " and losses beyond your risk are"} judged before costs on
        the whole position, with {risk.tolerance} of room for slippage. A trade you scaled out of counts by what it made in all.
      </p>
      {risk.sizes.length > 0 && (
        <>
          <h3>Your plan at the sizes you trade</h3>
          <table className="targets" aria-label="Your plan at the sizes you trade">
            <thead>
              <tr>
                <th scope="col">Contracts</th>
                <th scope="col">Stop</th>
                <th scope="col">At risk</th>
                {hasTarget && <th scope="col">Target</th>}
                <th scope="col">Trades</th>
              </tr>
            </thead>
            <tbody>
              {risk.sizes.map((s) => (
                <tr key={`${s.root}-${s.contracts}`}>
                  <th scope="row">
                    {s.contracts} {s.root}
                  </th>
                  <td>{s.stop}</td>
                  <td>{s.risk}</td>
                  {hasTarget && <td>{s.target ?? "n/a"}</td>}
                  <td>{s.n}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </>
  );
}
