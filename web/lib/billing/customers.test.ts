import { describe, expect, it, vi } from "vitest";
import { StripeCustomers } from "./customers";

describe("StripeCustomers", () => {
  it("deletes the customer, and treats one already gone as deleted", async () => {
    const del = vi.fn().mockResolvedValue({ id: "cus_1", deleted: true });
    const c = new StripeCustomers({ customers: { del } } as never);
    await c.deleteCustomer("cus_1");
    expect(del).toHaveBeenCalledWith("cus_1");
    del.mockRejectedValueOnce(Object.assign(new Error("No such customer"), { code: "resource_missing" }));
    await expect(c.deleteCustomer("cus_gone")).resolves.toBeUndefined();
    del.mockRejectedValueOnce(new Error("stripe down"));
    await expect(c.deleteCustomer("cus_2")).rejects.toThrow("stripe down");
  });
});
