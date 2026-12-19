import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, inject, it, vi } from "vitest";
import { eq } from "drizzle-orm";
import { createDb, type Db } from "@/db";
import * as s from "@/db/schema";
import { TEST_STRIPE_ENV, signed, stripeEvent } from "@/test/stripe-fixtures";

const current: { db: Db | null } = { db: null };
vi.mock("@/db", async (orig) => ({ ...(await orig<typeof import("@/db")>()), getDb: () => current.db }));

// The real client (constructEvent stays real); only the API calls an orphan makes are mocked.
const api = {
  subscriptions: { retrieve: vi.fn(), cancel: vi.fn() },
  customers: { del: vi.fn() },
};
vi.mock("@/lib/billing/stripe", async (orig) => {
  const real = await orig<typeof import("@/lib/billing/stripe")>();
  return {
    getStripe: (cfg: Parameters<typeof real.getStripe>[0]) =>
      Object.assign(Object.create(real.getStripe(cfg)), { subscriptions: api.subscriptions, customers: api.customers }),
  };
});

const { POST } = await import("./route");

let close: () => Promise<void>;
let trader: s.Trader;
beforeAll(() => {
  const made = createDb(inject("databaseUrl"));
  current.db = made.db;
  close = made.close;
});
afterAll(async () => {
  await close();
});
beforeEach(async () => {
  for (const [k, v] of Object.entries(TEST_STRIPE_ENV)) vi.stubEnv(k, v);
  api.subscriptions.retrieve.mockReset().mockResolvedValue({ status: "active" });
  api.subscriptions.cancel.mockReset().mockResolvedValue({ status: "canceled" });
  api.customers.del.mockReset().mockResolvedValue({ deleted: true });
  [trader] = await current.db!.insert(s.traders).values({ clerkUserId: `user_wh_${crypto.randomUUID()}` }).returning();
});
afterEach(() => {
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
});

const uid = () => crypto.randomUUID().replaceAll("-", "");
const post = (body: string, signature: string | null) =>
  POST(
    new Request("http://127.0.0.1/api/stripe/webhook", {
      method: "POST",
      body,
      headers: signature === null ? {} : { "stripe-signature": signature },
    }),
  );
const planOf = async () =>
  (await current.db!.query.traders.findFirst({ where: (t, { eq }) => eq(t.id, trader.id) }))!.planStatus;
const event = (name: Parameters<typeof stripeEvent>[0], cus: string, sub: string) =>
  stripeEvent(name, trader.id, {
    id: `evt_${uid()}`,
    object: name === "checkout.session.completed" ? { customer: cus, subscription: sub } : { customer: cus, id: sub },
  });

describe("POST /api/stripe/webhook", () => {
  it("applies Stripe CLI fixtures signed with the webhook secret: checkout activates, subscription.deleted deactivates", async () => {
    const [cus, sub] = [`cus_${uid()}`, `sub_${uid()}`];
    const a = signed(event("checkout.session.completed", cus, sub));
    const res = await post(a.body, a.signature);
    expect(res.status).toBe(200);
    expect(await planOf()).toBe("active");

    const d = signed(event("customer.subscription.deleted", cus, sub));
    expect((await post(d.body, d.signature)).status).toBe(200);
    expect(await planOf()).toBe("canceled");
  });

  it("answers 200 to a redelivery without applying it twice", async () => {
    const a = signed(event("checkout.session.completed", `cus_${uid()}`, `sub_${uid()}`));
    expect((await post(a.body, a.signature)).status).toBe(200);
    const again = await post(a.body, a.signature);
    expect(again.status).toBe(200);
    expect(await again.json()).toEqual({ received: true, outcome: "duplicate" });
  });

  it("rejects a body that isn't signed with our secret, or was changed after signing, and changes nothing", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    const e = event("checkout.session.completed", `cus_${uid()}`, `sub_${uid()}`);
    const forged = signed(e, "whsec_someone_else");
    expect((await post(forged.body, forged.signature)).status).toBe(400);
    const good = signed(e);
    // A client "upgrading" itself by editing a signed body.
    const tampered = good.body.replace('"paid"', '"no_payment_required"');
    expect((await post(tampered, good.signature)).status).toBe(400);
    expect((await post(good.body, null)).status).toBe(400);
    expect(await planOf()).toBe("free");
  });

  it("answers 503 when Stripe isn't configured, so Stripe retries later", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    vi.stubEnv("STRIPE_WEBHOOK_SECRET", "");
    const a = signed(event("checkout.session.completed", `cus_${uid()}`, `sub_${uid()}`));
    expect((await post(a.body, a.signature)).status).toBe(503);
    expect(await planOf()).toBe("free");
  });

  it("answers 503 when BILLING_DEPLOYMENT_ID is missing (it can't tell its own events from another's)", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    vi.stubEnv("BILLING_DEPLOYMENT_ID", "");
    const a = signed(event("checkout.session.completed", `cus_${uid()}`, `sub_${uid()}`));
    expect((await post(a.body, a.signature)).status).toBe(503);
    expect(await planOf()).toBe("free");
  });

  it("acknowledges another deployment's event with 200 other_deployment and cancels nothing, even for an unknown trader", async () => {
    await current.db!.delete(s.traders).where(eq(s.traders.id, trader.id));
    const e = event("checkout.session.completed", `cus_${uid()}`, `sub_${uid()}`);
    (e.data.object as { metadata: Record<string, string> }).metadata.deployment_id = "staging";
    const a = signed(e);
    const res = await post(a.body, a.signature);
    expect(res.status).toBe(200);
    expect(await res.json()).toEqual({ received: true, outcome: "other_deployment" });
    expect(api.subscriptions.cancel).not.toHaveBeenCalled();
    expect(api.customers.del).not.toHaveBeenCalled();
  });

  it("cancels in Stripe a checkout completed by a trader who has since deleted their account, and answers handled", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    const [cus, sub] = [`cus_${uid()}`, `sub_${uid()}`];
    await current.db!.delete(s.traders).where(eq(s.traders.id, trader.id));
    const e = event("checkout.session.completed", cus, sub);
    (e.data.object as { metadata: Record<string, string> }).metadata.new_customer = "true";
    const a = signed(e);
    const res = await post(a.body, a.signature);
    expect(res.status).toBe(200);
    expect(await res.json()).toEqual({ received: true, outcome: "orphan_canceled" });
    expect(api.subscriptions.cancel).toHaveBeenCalledWith(sub);
    expect(api.customers.del).toHaveBeenCalledWith(cus);
  });

  it("answers 500 (so Stripe retries) when canceling an orphan fails", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    vi.spyOn(console, "error").mockImplementation(() => {});
    await current.db!.delete(s.traders).where(eq(s.traders.id, trader.id));
    api.subscriptions.cancel.mockRejectedValueOnce(new Error("stripe down"));
    const a = signed(event("checkout.session.completed", `cus_${uid()}`, `sub_${uid()}`));
    expect((await post(a.body, a.signature)).status).toBe(500);
    expect((await post(a.body, a.signature)).status).toBe(200);
  });

  it("needs only the API key and signing secret, not the price", async () => {
    vi.stubEnv("STRIPE_PRICE_ID", "");
    const a = signed(event("checkout.session.completed", `cus_${uid()}`, `sub_${uid()}`));
    expect((await post(a.body, a.signature)).status).toBe(200);
    expect(await planOf()).toBe("active");
  });
});
