import { requireTrader } from "@/lib/auth";
import { billingEnforced, stripeConfig } from "@/lib/billing/config";
import { BillingButton } from "./billing-buttons";

export const metadata = { title: "Billing · Trading Coach" };

const STATUS_TEXT = {
  free: "You're on the free preview. You can preview any upload; getting your report needs a subscription.",
  active: "Your subscription is active.",
  // Also Stripe's "paused" (lib/billing/config.ts): word it for both.
  past_due:
    "Your subscription isn't being paid right now (a payment didn't go through, or it's paused). Fix it in the billing portal to keep getting reports.",
  canceled: "Your subscription has ended. Subscribe again to get new reports.",
} as const;

export default async function BillingPage(props: { searchParams: Promise<{ checkout?: string | string[] }> }) {
  const trader = await requireTrader();
  const { checkout } = await props.searchParams;

  if (!stripeConfig()) {
    return (
      <main>
        <h1>Billing</h1>
        <p role="status" data-testid="billing-not-configured">
          Billing isn&apos;t set up yet.{" "}
          {billingEnforced()
            ? "Getting a report needs a subscription, so reports are unavailable until it is."
            : "Uploads aren't limited in the meantime."}
        </p>
      </main>
    );
  }

  const status = trader.planStatus;
  return (
    <main>
      <h1>Billing</h1>
      {/* The query string comes from the browser: it only picks a message, never the plan. */}
      {checkout === "success" && status !== "active" && (
        <p role="status">Thanks. We&apos;re waiting for the payment provider to confirm; reload in a moment.</p>
      )}
      {checkout === "canceled" && status !== "active" && <p role="status">Checkout was canceled. Nothing was charged.</p>}
      <p data-testid="plan-status">{STATUS_TEXT[status]}</p>
      {status === "active" || status === "past_due" ? (
        <BillingButton kind="portal" label={status === "active" ? "Manage subscription" : "Fix your subscription"} />
      ) : (
        <BillingButton kind="checkout" label="Subscribe" />
      )}
    </main>
  );
}
