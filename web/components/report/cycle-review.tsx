/**
 * The cycle review section of a cycle report (plan Task 26): the coach's summary,
 * one row per before-vs-after comparison with the engine's verdict beside the
 * coach's note, and keep or drop for each rule of the plan. Every number is a
 * display string from the stored report; nothing is formatted here.
 */
import { VERDICT_TEXT, comparisonLabel, legacyRuleText } from "@/lib/report-labels";
import type { CycleReview } from "@/lib/report-types";
import { Amounts } from "./amounts";

export function CycleReviewSection({ review }: { review: CycleReview }) {
  return (
    <section aria-labelledby="cycle-review" data-section="cycle-review">
      <h2 id="cycle-review">Cycle {review.cycle_no.display} review</h2>
      <p className="headline">
        <Amounts text={review.summary} />
      </p>
      <table className="changes" aria-label="What changed">
        <thead>
          <tr>
            <th scope="col">Measure</th>
            <th scope="col">Before</th>
            <th scope="col">This cycle</th>
            <th scope="col">Beyond noise?</th>
            <th scope="col">What it means</th>
          </tr>
        </thead>
        <tbody>
          {review.changes.map((c) => (
            <tr key={c.comparison_id}>
              <th scope="row">{comparisonLabel(c.comparison_id, review.rules)}</th>
              <td>
                <Amounts text={c.before?.display ?? "n/a"} />
              </td>
              <td>
                <Amounts text={c.after?.display ?? "n/a"} />
              </td>
              <td>
                <span className={`chip chip-${c.verdict}`}>{VERDICT_TEXT[c.verdict]}</span>
              </td>
              <td>
                <Amounts text={c.note} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <ul aria-label="Keep or drop">
        {review.rules.map((r) => (
          <li key={r.rule_ref}>
            <strong>
              {r.decision === "keep" ? "Keep" : "Drop"}: {r.rule_text ?? legacyRuleText(r.rule)}
            </strong>{" "}
            (kept on {r.days_kept.display} of {r.days_total.display} days)
            <p className="why">
              <Amounts text={r.why} />
            </p>
          </li>
        ))}
      </ul>
    </section>
  );
}
