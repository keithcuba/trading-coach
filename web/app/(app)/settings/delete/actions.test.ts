import { afterEach, describe, expect, it, vi } from "vitest";
import { BillingNotConfiguredError } from "@/lib/billing/customers";

const deleteAll = vi.fn();
vi.mock("@/lib/auth", () => ({
  requireTrader: async () => ({ id: "t1", clerkUserId: "u1" }),
  authMode: () => "clerk",
}));
vi.mock("@/db", () => ({ getDb: () => ({}) }));
vi.mock("@/lib/auth/users", () => ({ authUserDirectory: () => ({}) }));
vi.mock("@/lib/billing/customers", async (orig) => ({
  ...(await orig<typeof import("@/lib/billing/customers")>()),
  billingCustomers: async () => ({}),
}));
vi.mock("@/lib/delete-all", () => ({ deleteAllForTrader: (...a: unknown[]) => deleteAll(...a) }));
vi.mock("next/navigation", () => ({
  redirect: (url: string) => {
    throw new Error(`REDIRECT ${url}`);
  },
}));

const { deleteAllAction } = await import("./actions");
const { CONFIRM_WORD } = await import("./confirm");
const form = () => {
  const f = new FormData();
  f.set("confirm", CONFIRM_WORD);
  return f;
};

afterEach(() => vi.restoreAllMocks());

describe("deleteAllAction refusals", () => {
  it("says billing isn't configured when Stripe can't be reached for lack of settings (retrying can't help)", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    deleteAll.mockRejectedValueOnce(new BillingNotConfiguredError());
    expect(await deleteAllAction({}, form())).toEqual({
      error: "Billing is not configured on this server; contact support.",
    });
  });

  it("keeps the generic retry message for other failures", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    deleteAll.mockRejectedValueOnce(new Error("stripe down"));
    const state = await deleteAllAction({}, form());
    expect(state.error).toMatch(/try again/);
  });
});
