/**
 * The report, in the order of spec §8.4: headline, where you stand, findings
 * with confidence chips, playbook, next-100 table, not sure yet, footer.
 *
 * Shared by the trader's report page (mode "owner": adopt checkboxes) and the
 * public share page (mode "shared": read-only). Every number shown is a
 * display string from the stored ResolvedReport; nothing is formatted here.
 * A held, failed or pending report renders a fixed sentence and nothing else.
 */
import type { ReactNode } from "react";
import { AdoptCheckbox } from "./adopt-checkbox";
import { CycleReviewSection } from "./cycle-review";
import {
  FAILED_MESSAGE,
  FOOTER,
  HELD_MESSAGE,
  PENDING_MESSAGE,
  confidenceText,
  ruleText,
  statLabel,
  targetLabel,
} from "@/lib/report-labels";
import type { ReportView } from "@/lib/report-types";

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
  const { report, confidence } = view;

  return (
    <article className="report" aria-label="Report">
      <Section id="headline" title="The headline">
        <p className="headline">{report.headline}</p>
      </Section>

      {report.cycle_review && <CycleReviewSection review={report.cycle_review} />}

      <Section id="where-you-stand" title="Where you stand">
        <dl className="stats">
          {report.where_you_stand.map((s) => (
            <div key={s.field_id}>
              <dt>{statLabel(s.field_id)}</dt>
              <dd>{s.display}</dd>
            </div>
          ))}
        </dl>
      </Section>

      <Section id="findings" title="Findings">
        {report.findings.length === 0 ? (
          <p>Nothing stood out clearly enough to call a finding yet.</p>
        ) : (
          <ol className="findings">
            {report.findings.map((f) => {
              const label = confidence[f.finding_id];
              return (
                <li key={f.finding_id}>
                  <h3>{f.title}</h3>
                  <p>
                    <span className={`chip chip-${label ?? "unknown"}`} aria-label={`Confidence: ${confidenceText(label)}`}>
                      {confidenceText(label)}
                    </span>
                  </p>
                  <p>{f.evidence}</p>
                  <p>
                    What it cost: <strong>{f.cost.display}</strong>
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
              const text = ruleText(r.rule);
              const key = r.rule.id ?? `${r.rule.kind}-${i}`;
              return (
                <li key={key}>
                  {mode === "owner" ? (
                    <AdoptCheckbox reportId={reportId} ruleId={key} label={text} />
                  ) : (
                    <strong>{text}</strong>
                  )}
                  <p className="why">Why, from your record: {r.why}</p>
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
                <th scope="col">Why</th>
              </tr>
            </thead>
            <tbody>
              {report.next_100.map((t) => (
                <tr key={t.target_id}>
                  <th scope="row">{targetLabel(t.target_id)}</th>
                  <td>{t.why}</td>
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
              <li key={u.segment_id}>{u.note}</li>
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
