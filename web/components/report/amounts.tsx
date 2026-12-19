/**
 * Engine display text with every signed number kept on one line (lib/amounts.ts):
 * "netted −$2,009" never wraps between "−" and "$2,009" on the report page, the
 * share page or the PDF, which all render this component.
 */
import { Fragment } from "react";
import { splitAmounts } from "@/lib/amounts";

export function Amounts({ text }: { text: string }) {
  return (
    <>
      {splitAmounts(text).map((p, i) =>
        p.amount ? (
          <span key={i} className="amount">
            {p.text}
          </span>
        ) : (
          <Fragment key={i}>{p.text}</Fragment>
        ),
      )}
    </>
  );
}
