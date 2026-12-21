/**
 * The report, in the order of spec §8.4: headline, where you stand, findings
 * with confidence chips, playbook, next-100 table, not sure yet, footer.
 *
 * Shared by the trader's report page (mode "owner": adopt checkboxes) and the
 * public share page (mode "shared": read-only). Every number, confidence
 * name and rule sentence shown is a display string the engine put in the
 * stored ResolvedReport; nothing is formatted here (signed amounts are only kept
 * on one line, components/report/amounts.tsx). A report stored before
 * those display fields existed falls back: a "confidence not available" chip,
 * a rule sentence from the stored spec, no baseline/target columns.
 * A held, failed or pending report renders a fixed sentence and nothing else.
 */
import type { ReactNode } from "react";
import { AdoptCheckbox } from "./adopt-checkbox";
import { Amounts } from "./amounts";
import { CycleReviewSection } from "./cycle-review";
import { RiskSection } from "./risk-section";
import {
  FAILED_MESSAGE,
  FOOTER,
  HELD_MESSAGE,
  NO_BASELINE,
  NO_CONFIDENCE,
  PENDING_MESSAGE,
  legacyRuleText,
  statLabel,
  targetLabel,
} from "@/lib/report-labels";
import { CONFIDENCE_LABELS, type ReportView } from "@/lib/report-types";

export type ReportMode = "owner" | "shared";

function Section({ id, title, children }: { id: string; title: string; children: ReactNode }) {
  return (
    <section aria-labelledby={id} data-section={id}>
      <h2 id={id}>{title}</h2>
      {children}
    </section>
  );
}

export function ReportStatusMessage({ view }: { view: Exclude<ReportView, { status: "ready" }> }) {
  switch (view.status) {
    case "pending":
      return <p role="status">{PENDING_MESSAGE}</p>;
    case "held":
      return <p role="status">{HELD_MESSAGE}</p>;
    case "failed":
      return <p role="alert">{FAILED_MESSAGE}</p>;
  }
}

export function ReportBody({ view, mode, reportId }: { view: ReportView; mode: ReportMode; reportId: string }) {
  if (view.status !== "ready") {
    return (
      <>
        <ReportStatusMessage view={view} />
        <footer className="report-footer" data-section="footer">
          <p>{FOOTER}</p>
        </footer>
      </>
    );
  }
  const { report } = view;
  // Columns only when the engine wrote the strings (a newer report); never computed here.
  const hasTargetColumns = report.next_100.some((t) => t.target_display != null);

  return (
    <article className="report" aria-label="Report">
      <Section id="headline" title="The headline">
        <p className="headline">
          <Amounts text={report.headline} />
        </p>
      </Section>

      {report.cycle_review && <CycleReviewSection review={report.cycle_review} />}

      <Section id="where-you-stand" title="Where you stand">
        <dl className="stats">
          {report.where_you_stand.map((s) => (
            <div key={s.field_id}>
              <dt>{statLabel(s.field_id)}</dt>
              <dd>
                <Amounts text={s.display} />
              </dd>
            </div>
          ))}
        </dl>
      </Section>

      {report.risk && (
        <Section id="risk" title="Your risk plan">
          <RiskSection risk={report.risk} />
        </Section>
      )}

      <Section id="findings" title="Findings">
        {report.findings.length === 0 ? (
          <p>Nothing stood out clearly enough to call a finding yet.</p>
        ) : (
          <ol className="findings">
            {report.findings.map((f) => {
              const code = (CONFIDENCE_LABELS as readonly string[]).includes(f.confidence ?? "") ? f.confidence : "unknown";
              const name = f.confidence_label ?? NO_CONFIDENCE;
              return (
                <li key={f.finding_id}>
                  <h3>
                    <Amounts text={f.title} />
                  </h3>
                  <p>
                    <span className={`chip chip-${code}`} aria-label={`Confidence: ${name}`}>
                      {name}
                    </span>
                  </p>
                  <p>
                    <Amounts text={f.evidence} />
                  </p>
                  <p>
                    What it cost: <strong>
                      <Amounts text={f.cost.display} />
                    </strong>
                  </p>
                </li>
              );
            })}
          </ol>
        )}
      </Section>

      <Section id="playbook" title="Your playbook">
        {report.playbook.length === 0 ? (
          <p>No rules yet.</p>
        ) : (
          <ul className="playbook">
            {report.playbook.map((r, i) => {
              const text = r.rule_text ?? legacyRuleText(r.rule);
              const key = r.rule.id ?? `${r.rule.kind}-${i}`;
              return (
                <li key={key}>
                  {mode === "owner" ? (
                    <AdoptCheckbox reportId={reportId} ruleId={key} label={text} />
                  ) : (
                    <strong>
                      <Amounts text={text} />
                    </strong>
                  )}
                  <p className="why">Why, from your record: <Amounts text={r.why} />
                  </p>
                </li>
              );
            })}
          </ul>
        )}
      </Section>

      <Section id="next-100" title="Next 100 trades">
        {report.next_100.length === 0 ? (
          <p>No targets yet.</p>
        ) : (
          <table className="targets">
            <thead>
              <tr>
                <th scope="col">Metric</th>
                {hasTargetColumns && (
                  <>
                    <th scope="col">Now</th>
                    <th scope="col">Target, next 100 trades</th>
                  </>
                )}
                <th scope="col">Why</th>
              </tr>
            </thead>
            <tbody>
              {report.next_100.map((t) => (
                <tr key={t.target_id}>
                  <th scope="row">{targetLabel(t.target_id)}</th>
                  {hasTargetColumns && (
                    <>
                      <td>
                        <Amounts text={t.baseline_display ?? NO_BASELINE} />
                      </td>
                      <td>
                        <Amounts text={t.target_display ?? ""} />
                      </td>
                    </>
                  )}
                  <td>
                    <Amounts text={t.why} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Section>

      <Section id="not-sure-yet" title="What we're not sure about yet">
        {report.not_sure_yet.length === 0 ? (
          <p>Nothing pending.</p>
        ) : (
          <ul>
            {report.not_sure_yet.map((u) => (
              <li key={u.segment_id}>
                <Amounts text={u.note} />
              </li>
            ))}
          </ul>
        )}
      </Section>

      <footer className="report-footer" data-section="footer">
        <p>{report.footer || FOOTER}</p>
      </footer>
    </article>
  );
}
