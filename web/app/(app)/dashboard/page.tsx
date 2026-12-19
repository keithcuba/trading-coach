import Link from "next/link";
import { getDb } from "@/db";
import { requireTrader } from "@/lib/auth";
import { keyWrapperFromEnv } from "@/lib/crypto";
import { activePlan } from "@/lib/plans";
import { ruleText, targetLabel } from "@/lib/report-labels";

export const metadata = { title: "Dashboard · Trading Coach" };

export default async function DashboardPage() {
  const trader = await requireTrader();
  const plan = await activePlan(getDb(), keyWrapperFromEnv(), trader.id);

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
            Cycle {plan.cycleNo}, adopted {plan.adoptedAt.toISOString().slice(0, 10)}
          </h2>
          <ul aria-label="Adopted rules">
            {plan.rules.map((r, i) => (
              <li key={r.id ?? `${r.kind}-${i}`}>{ruleText(r)}</li>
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
        </section>
      )}
    </main>
  );
}
