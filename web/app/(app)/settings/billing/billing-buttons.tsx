"use client";

import { useActionState } from "react";
import { openBillingPortal, startCheckout, type BillingState } from "./actions";

export function BillingButton({ kind, label }: { kind: "checkout" | "portal"; label: string }) {
  const [state, action, pending] = useActionState<BillingState>(
    kind === "checkout" ? startCheckout : openBillingPortal,
    {},
  );
  return (
    <form action={action} aria-label={label}>
      {state.error && (
        <p role="alert" className="error">
          {state.error}
        </p>
      )}
      <button type="submit" disabled={pending}>
        {label}
      </button>
    </form>
  );
}
