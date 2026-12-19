import Link from "next/link";
import { getDb } from "@/db";
import { requireTrader } from "@/lib/auth";
import { keyWrapperFromEnv } from "@/lib/crypto";
import { activePlan, pastCycleReviews, type PlanProgress } from "@/lib/plans";
import { STATUS_TEXT, legacyRuleText, targetLabel } from "@/lib/report-labels";

export const metadata = { title: "Dashboard · Trading Coach" };

const day = (d: Date) => d.toISOString().slice(0, 10);

/**
 * The current plan and its progress after each upload (spec §5 item 5, §9.5).
 * Every number is a display string the worker stored from the engine
 * (plans.progress_enc); nothing is computed or formatted here.
 */
function Progress({ progress }: { progress: PlanProgress }) {
  return (
    <>
      <p data-testid="cycle-progress">
        {progress.n_so_far} of {progress.of} trades this cycle
        {progress.cycle_complete ? " · cycle complete" : ""}
      </p>
      <h3>Rule adherence</h3>
      <ul aria-label="Rule adherence">
        {progress.rules.map((r, i) => (
          <li key={r.rule.id ?? `${r.rule.kind}-${i}`}>
            <strong>{r.rule_text ?? legacyRuleText(r.rule)}</strong>: kept on {r.days_kept} of {r.days_total} days ({r.decisions_kept} of{" "}
            {r.decisions_total} trades).{" "}
            {r.scope === "day" ? "Days you kept it" : "Trades that kept it"}: {r.net_kept};{" "}
            {r.scope === "day" ? "days you broke it" : "trades that broke it"}: {r.net_broken}.
            {r.days_unmeasured !== "0" &&
              (r.rule.kind === "exit_at_plan"
                ? ` ${r.days_unmeasured} days couldn't be measured (an exit not linked to an uploaded order: upload your orders export with your fills).`
                : ` ${r.days_unmeasured} days couldn't be measured (no 1R).`)}
          </li>
        ))}
      </ul>
      {progress.targets.length > 0 && (
        <>
          <h3>Targets</h3>
          <table aria-label="Target progress">
            <thead>
              <tr>
                <th scope="col">Target</th>
                <th scope="col">So far</th>
                <th scope="col">Goal</th>
                <th scope="col">Trades</th>
                <th scope="col">Status</th>
              </tr>
            </thead>
            <tbody>
              {progress.targets.map((t) => (
                <tr key={t.metric_id}>
                  <th scope="row">{targetLabel(`target.${t.metric_id}`)}</th>
                  <td>{t.value}</td>
                  <td>{t.target}</td>
                  <td>
                    {t.n_so_far} of {t.of}
                  </td>
                  <td>{STATUS_TEXT[t.status]}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </>
  );
}

export default async function DashboardPage() {
  const trader = await requireTrader();
  const db = getDb();
  const plan = await activePlan(db, keyWrapperFromEnv(), trader.id);
  const past = plan ? await pastCycleReviews(db, trader.id, plan.cycleNo) : [];

  return (
    <main>
      <h1>Your plan</h1>
      {!plan ? (
        <p>
          You haven&apos;t adopted a plan yet. Open a report and adopt the playbook rules you want to follow.{" "}
          <Link href="/upload">Upload a fills export</Link>
        </p>
      ) : (
        <section aria-labelledby="plan" data-section="plan">
          <h2 id="plan">
            Cycle {plan.cycleNo}, adopted {day(plan.adoptedAt)}
          </h2>
          <ul aria-label="Adopted rules">
            {plan.rules.map((r, i) => (
              <li key={r.id ?? `${r.kind}-${i}`}>{plan.rule_texts?.[i] ?? legacyRuleText(r)}</li>
            ))}
          </ul>
          {plan.targets.length > 0 && (
            <ul aria-label="Targets">
              {plan.targets.map((t) => (
                <li key={t.metric_id}>{targetLabel(`target.${t.metric_id}`)}</li>
              ))}
            </ul>
          )}
          {plan.sourceReportId && (
            <p>
              <Link href={`/reports/${plan.sourceReportId}`}>The report these rules came from</Link>
            </p>
          )}

          <h2>Progress</h2>
          {plan.progress ? (
            <>
              <Progress progress={plan.progress} />
              {plan.progressAt && <p className="hint">Updated {day(plan.progressAt)}, after your latest upload.</p>}
            </>
          ) : (
            <p>No progress yet: it shows here after your next upload.</p>
          )}
          {plan.cycleReportId && (
            <p>
              <Link href={`/reports/${plan.cycleReportId}`}>Read your cycle {plan.cycleNo} review</Link>
            </p>
          )}
          {past.length > 0 && (
            <>
              <h2>Earlier cycles</h2>
              <ul aria-label="Earlier cycle reviews">
                {past.map((p) => (
                  <li key={p.reportId}>
                    <Link href={`/reports/${p.reportId}`}>Cycle {p.cycleNo} review</Link>
                  </li>
                ))}
              </ul>
            </>
          )}
        </section>
      )}
    </main>
  );
}
