import { eq } from "drizzle-orm";
import { afterAll, beforeAll, beforeEach, describe, expect, inject, it, vi } from "vitest";
import { createDb, type Db } from "@/db";
import * as s from "@/db/schema";
import { TEST_DEPLOYMENT_ID, stripeEvent } from "@/test/stripe-fixtures";
import type { BillingCustomers } from "./customers";
import { handleStripeEvent as handle } from "./webhook";

let db: Db;
let close: () => Promise<void>;
let trader: s.Trader;

beforeAll(() => {
  ({ db, close } = createDb(inject("databaseUrl")));
});
afterAll(async () => {
  await close();
});

const uid = () => crypto.randomUUID().replaceAll("-", "");
// Fresh Stripe ids per test: customer ids are unique across traders.
let ids: { cus: string; sub: string };
// Stripe mocked: only orphans (deleted traders) call it.
let billing: { [K in keyof BillingCustomers]: ReturnType<typeof vi.fn> };
const handleStripeEvent = (d: Db, e: Parameters<typeof handle>[1]) => handle(d, e, billing as unknown as BillingCustomers, TEST_DEPLOYMENT_ID);
beforeEach(async () => {
  billing = {
    deleteCustomer: vi.fn().mockResolvedValue(undefined),
    cancelSubscription: vi.fn().mockResolvedValue(undefined),
    closeCheckoutSession: vi.fn().mockResolvedValue(undefined),
  };
  [trader] = await db.insert(s.traders).values({ clerkUserId: `user_billing_${uid()}` }).returning();
  ids = { cus: `cus_${uid()}`, sub: `sub_${uid()}` };
});

const reload = async () => (await db.query.traders.findFirst({ where: (t, { eq }) => eq(t.id, trader.id) }))!;
const ev = (name: Parameters<typeof stripeEvent>[0], over: Parameters<typeof stripeEvent>[2] = {}) =>
  stripeEvent(name, trader.id, {
    id: over.id ?? `evt_${uid()}`,
    created: over.created,
    object: { customer: ids.cus, ...(name === "checkout.session.completed" ? { subscription: ids.sub } : { id: ids.sub }), ...over.object },
  });

describe("stripe webhook events", () => {
  it("checkout.session.completed activates the trader named by our client_reference_id", async () => {
    expect(trader.planStatus).toBe("free");
    expect(await handleStripeEvent(db, ev("checkout.session.completed"))).toBe("processed");
    const t = await reload();
    expect(t.planStatus).toBe("active");
    expect(t.stripeCustomerId).toBe(ids.cus);
    expect(t.stripeSubscriptionId).toBe(ids.sub);
    expect(t.planUpdatedAt?.getTime()).toBe(1797800000 * 1000);
  });

  it("customer.subscription.deleted deactivates", async () => {
    await handleStripeEvent(db, ev("checkout.session.completed"));
    expect(await handleStripeEvent(db, ev("customer.subscription.deleted"))).toBe("processed");
    expect((await reload()).planStatus).toBe("canceled");
  });

  it("customer.subscription.updated follows the subscription's status", async () => {
    await handleStripeEvent(db, ev("checkout.session.completed"));
    await handleStripeEvent(db, ev("customer.subscription.updated"));
    expect((await reload()).planStatus).toBe("past_due");
    await handleStripeEvent(db, ev("customer.subscription.updated", { created: 1797950000, object: { status: "active" } }));
    expect((await reload()).planStatus).toBe("active");
  });

  it("is idempotent: a redelivered event id is recorded once and not applied again", async () => {
    const completed = ev("checkout.session.completed");
    await handleStripeEvent(db, completed);
    await handleStripeEvent(db, ev("customer.subscription.deleted"));
    // Stripe resends the old checkout event: it must not reactivate the trader.
    expect(await handleStripeEvent(db, completed)).toBe("duplicate");
    expect((await reload()).planStatus).toBe("canceled");
    const { rows } = await db.$client.query("SELECT count(*)::int AS n FROM stripe_events WHERE id = $1", [completed.id]);
    expect(rows[0].n).toBe(1);
  });

  it("ignores events older than the last one applied (Stripe doesn't order deliveries)", async () => {
    await handleStripeEvent(db, ev("checkout.session.completed"));
    await handleStripeEvent(db, ev("customer.subscription.deleted"));
    // A past_due update created before the deletion arrives late.
    expect(await handleStripeEvent(db, ev("customer.subscription.updated", { created: 1797900000 }))).toBe("ignored");
    expect((await reload()).planStatus).toBe("canceled");
  });

  it("finds the trader from subscription metadata when the subscription event comes before checkout's", async () => {
    expect(
      await handleStripeEvent(db, ev("customer.subscription.updated", { created: 1797800000, object: { status: "active" } })),
    ).toBe("processed");
    const t = await reload();
    expect(t.planStatus).toBe("active");
    expect(t.stripeCustomerId).toBe(ids.cus);
  });

  it("an old subscription ending doesn't cancel the trader's current one", async () => {
    await handleStripeEvent(db, ev("checkout.session.completed"));
    const old = `sub_${uid()}`;
    expect(await handleStripeEvent(db, ev("customer.subscription.deleted", { object: { id: old } }))).toBe("ignored");
    expect((await reload()).planStatus).toBe("active");
  });

  it("ignores checkout sessions that aren't a paid subscription, bad trader ids and other event types", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    expect(await handleStripeEvent(db, ev("checkout.session.completed", { object: { mode: "payment" } }))).toBe("ignored");
    expect(await handleStripeEvent(db, ev("checkout.session.completed", { object: { payment_status: "unpaid" } }))).toBe("ignored");
    expect(
      await handleStripeEvent(
        db,
        ev("checkout.session.completed", { object: { client_reference_id: crypto.randomUUID(), metadata: { deployment_id: TEST_DEPLOYMENT_ID } } }),
      ),
    ).toBe("orphan_canceled"); // an id of ours with no row: see the orphan tests
    expect(
      await handleStripeEvent(db, ev("checkout.session.completed", { object: { client_reference_id: "not-a-uuid", metadata: { deployment_id: TEST_DEPLOYMENT_ID } } })),
    ).toBe("ignored");
    const other = { ...ev("checkout.session.completed"), type: "invoice.paid" } as unknown as Parameters<typeof handleStripeEvent>[1];
    expect(await handleStripeEvent(db, other)).toBe("ignored");
    expect((await reload()).planStatus).toBe("free");
  });

  it("a deleted trader's subscription ending is recorded and ignored", async () => {
    await db.delete(s.traders).where(eq(s.traders.id, trader.id));
    expect(await handleStripeEvent(db, ev("customer.subscription.deleted"))).toBe("ignored");
    expect(billing.cancelSubscription).not.toHaveBeenCalled();
  });

  it("customer.subscription.created follows the subscription's status too", async () => {
    const created = { ...ev("customer.subscription.updated", { object: { status: "active" } }), type: "customer.subscription.created" };
    expect(await handleStripeEvent(db, created as Parameters<typeof handle>[1])).toBe("processed");
    expect((await reload()).planStatus).toBe("active");
  });

  it("at the same created second, a cancellation of the current subscription isn't undone", async () => {
    await handleStripeEvent(db, ev("checkout.session.completed", { created: 1797900000 }));
    await handleStripeEvent(db, ev("customer.subscription.deleted", { created: 1797950000 }));
    expect(
      await handleStripeEvent(db, ev("customer.subscription.updated", { created: 1797950000, object: { status: "active" } })),
    ).toBe("ignored");
    expect((await reload()).planStatus).toBe("canceled");
  });

  it("answers conflict (handled, no retry loop) when the customer is already stored on another trader", async () => {
    const errors = vi.spyOn(console, "error").mockImplementation(() => {});
    await db.insert(s.traders).values({ clerkUserId: `user_other_${uid()}`, stripeCustomerId: ids.cus });
    expect(await handleStripeEvent(db, ev("checkout.session.completed", { object: { customer: ids.cus } }))).toBe("conflict");
    expect((await reload()).planStatus).toBe("free");
    expect(errors).toHaveBeenCalled();
    errors.mockRestore();
  });
});

describe("stripe webhook events for a trader who deleted their account (orphans)", () => {
  const goneTrader = async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    await db.delete(s.traders).where(eq(s.traders.id, trader.id));
  };
  const recorded = async (id: string) =>
    (await db.$client.query("SELECT count(*)::int AS n FROM stripe_events WHERE id = $1", [id])).rows[0].n;

  it("checkout completed after the trader was deleted: cancels the subscription and deletes the customer Checkout made", async () => {
    await goneTrader();
    const e = ev("checkout.session.completed", { object: { metadata: { trader_id: trader.id, deployment_id: TEST_DEPLOYMENT_ID, new_customer: "true" } } });
    expect(await handleStripeEvent(db, e)).toBe("orphan_canceled");
    expect(billing.cancelSubscription).toHaveBeenCalledWith(ids.sub);
    expect(billing.deleteCustomer).toHaveBeenCalledWith(ids.cus);
    expect(await recorded(e.id)).toBe(1);
    // Redelivery: already handled.
    expect(await handleStripeEvent(db, e)).toBe("duplicate");
    expect(billing.cancelSubscription).toHaveBeenCalledTimes(1);
  });

  it("leaves a customer Checkout didn't make, but still cancels the subscription", async () => {
    await goneTrader();
    expect(await handleStripeEvent(db, ev("checkout.session.completed"))).toBe("orphan_canceled");
    expect(billing.cancelSubscription).toHaveBeenCalledWith(ids.sub);
    expect(billing.deleteCustomer).not.toHaveBeenCalled();
  });

  it("an active subscription event for a deleted trader cancels it (created and updated)", async () => {
    await goneTrader();
    const created = {
      ...ev("customer.subscription.updated", { object: { status: "active", metadata: { trader_id: trader.id, deployment_id: TEST_DEPLOYMENT_ID, new_customer: "true" } } }),
      type: "customer.subscription.created",
    } as Parameters<typeof handle>[1];
    expect(await handleStripeEvent(db, created)).toBe("orphan_canceled");
    expect(billing.cancelSubscription).toHaveBeenCalledWith(ids.sub);
    expect(billing.deleteCustomer).toHaveBeenCalledWith(ids.cus);
    expect(await handleStripeEvent(db, ev("customer.subscription.updated", { object: { status: "active" } }))).toBe(
      "orphan_canceled",
    );
  });

  it("if Stripe fails, nothing is recorded, so Stripe's retry cancels it", async () => {
    await goneTrader();
    billing.cancelSubscription.mockRejectedValueOnce(new Error("stripe down"));
    const e = ev("checkout.session.completed");
    await expect(handleStripeEvent(db, e)).rejects.toThrow("stripe down");
    expect(await recorded(e.id)).toBe(0);
    expect(await handleStripeEvent(db, e)).toBe("orphan_canceled");
  });

  it("events naming no trader id of ours stay ignored, with no Stripe calls", async () => {
    await goneTrader();
    expect(
      await handleStripeEvent(db, ev("checkout.session.completed", { object: { client_reference_id: null, metadata: { deployment_id: TEST_DEPLOYMENT_ID } } })),
    ).toBe("ignored");
    expect(
      await handleStripeEvent(db, ev("customer.subscription.updated", { object: { status: "active", metadata: { deployment_id: TEST_DEPLOYMENT_ID } } })),
    ).toBe("ignored");
    expect(billing.cancelSubscription).not.toHaveBeenCalled();
  });
});

describe("other deployments on the same Stripe account", () => {
  const recorded = async (id: string) =>
    (await db.$client.query("SELECT count(*)::int AS n FROM stripe_events WHERE id = $1", [id])).rows[0].n;
  const foreign = [
    ["another deployment's id", { deployment_id: "staging" }],
    ["no deployment id", {}],
  ] as const;

  for (const [label, extra] of foreign) {
    it(`does nothing for an event with ${label}, even for a trader with no row (no orphan cancel)`, async () => {
      const meta = { trader_id: trader.id, ...extra };
      const e = ev("checkout.session.completed", { object: { metadata: meta } });
      expect(await handleStripeEvent(db, e)).toBe("other_deployment");
      expect((await reload()).planStatus).toBe("free");
      expect(await recorded(e.id)).toBe(0);
      const sub = ev("customer.subscription.updated", { object: { status: "active", metadata: meta } });
      expect(await handleStripeEvent(db, sub)).toBe("other_deployment");
      await db.delete(s.traders).where(eq(s.traders.id, trader.id));
      expect(await handleStripeEvent(db, e)).toBe("other_deployment");
      expect(await handleStripeEvent(db, sub)).toBe("other_deployment");
      const ended = ev("customer.subscription.deleted", { object: { metadata: meta } });
      expect(await handleStripeEvent(db, ended)).toBe("other_deployment");
      expect(billing.cancelSubscription).not.toHaveBeenCalled();
      expect(billing.deleteCustomer).not.toHaveBeenCalled();
    });
  }
});

describe("past_due grace anchor (plan_past_due_at)", () => {
  it("is set when the plan first becomes past_due and kept by later past_due events", async () => {
    await handleStripeEvent(db, ev("checkout.session.completed", { created: 1797800000 }));
    expect((await reload()).planPastDueAt).toBeNull();
    await handleStripeEvent(db, ev("customer.subscription.updated", { created: 1797900000 })); // fixture: past_due
    expect((await reload()).planPastDueAt?.getTime()).toBe(1797900000 * 1000);
    await handleStripeEvent(db, ev("customer.subscription.updated", { created: 1797950000 }));
    const t = await reload();
    expect(t.planStatus).toBe("past_due");
    expect(t.planUpdatedAt?.getTime()).toBe(1797950000 * 1000);
    expect(t.planPastDueAt?.getTime()).toBe(1797900000 * 1000);
  });

  it("is cleared on recovery, and set afresh by the next transition", async () => {
    await handleStripeEvent(db, ev("customer.subscription.updated", { created: 1797900000 }));
    await handleStripeEvent(db, ev("customer.subscription.updated", { created: 1797910000, object: { status: "active" } }));
    expect((await reload()).planPastDueAt).toBeNull();
    await handleStripeEvent(db, ev("customer.subscription.updated", { created: 1797920000 }));
    expect((await reload()).planPastDueAt?.getTime()).toBe(1797920000 * 1000);
  });
});
