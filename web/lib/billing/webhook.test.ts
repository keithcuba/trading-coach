import { eq } from "drizzle-orm";
import { afterAll, beforeAll, beforeEach, describe, expect, inject, it } from "vitest";
import { createDb, type Db } from "@/db";
import * as s from "@/db/schema";
import { stripeEvent } from "@/test/stripe-fixtures";
import { handleStripeEvent } from "./webhook";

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
beforeEach(async () => {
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

  it("ignores checkout sessions that aren't a paid subscription, unknown traders and other event types", async () => {
    expect(await handleStripeEvent(db, ev("checkout.session.completed", { object: { mode: "payment" } }))).toBe("ignored");
    expect(await handleStripeEvent(db, ev("checkout.session.completed", { object: { payment_status: "unpaid" } }))).toBe("ignored");
    expect(
      await handleStripeEvent(
        db,
        ev("checkout.session.completed", { object: { client_reference_id: crypto.randomUUID(), metadata: {} } }),
      ),
    ).toBe("ignored");
    expect(
      await handleStripeEvent(db, ev("checkout.session.completed", { object: { client_reference_id: "not-a-uuid", metadata: {} } })),
    ).toBe("ignored");
    const other = { ...ev("checkout.session.completed"), type: "invoice.paid" } as unknown as Parameters<typeof handleStripeEvent>[1];
    expect(await handleStripeEvent(db, other)).toBe("ignored");
    expect((await reload()).planStatus).toBe("free");
  });

  it("a deleted trader's events are recorded and ignored", async () => {
    await db.delete(s.traders).where(eq(s.traders.id, trader.id));
    expect(await handleStripeEvent(db, ev("customer.subscription.deleted"))).toBe("ignored");
  });
});
