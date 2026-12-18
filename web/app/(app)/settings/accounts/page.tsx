import { asc, eq } from "drizzle-orm";
import { getDb } from "@/db";
import { accounts } from "@/db/schema";
import { formatCommission } from "@/lib/accounts";
import { requireTrader } from "@/lib/auth";
import { createAccount, deleteAccount, updateAccount } from "./actions";
import { AccountForm } from "./account-form";

export const metadata = { title: "Accounts · Trading Coach" };

export default async function AccountsPage() {
  const trader = await requireTrader();
  const rows = await getDb()
    .select()
    .from(accounts)
    .where(eq(accounts.traderId, trader.id))
    .orderBy(asc(accounts.externalName));

  return (
    <main>
      <h1>Accounts</h1>
      <p>
        List each account you trade, named as it appears in your platform&apos;s export. Sim accounts are left out of
        your report by default.
      </p>

      <h2>Your accounts</h2>
      {rows.length === 0 ? (
        <p>No accounts yet.</p>
      ) : (
        rows.map((a) => (
          <AccountForm
            key={a.id}
            label={`Account ${a.externalName}`}
            idPrefix={`acct-${a.id}`}
            submitLabel="Save"
            action={updateAccount.bind(null, a.id)}
            onDelete={deleteAccount.bind(null, a.id)}
            values={{
              externalName: a.externalName,
              kind: a.kind,
              commissionPerSide: formatCommission(a.commissionPerSide),
              drawdownLimit: a.drawdownLimit ?? "",
              drawdownType: a.drawdownType ?? "",
            }}
          />
        ))
      )}

      <h2>Add an account</h2>
      <AccountForm
        label="Add account"
        idPrefix="new"
        submitLabel="Add account"
        action={createAccount}
        resetOnSave
        defaultCommission={trader.defaultCommissionPerSide ? formatCommission(trader.defaultCommissionPerSide) : ""}
      />
    </main>
  );
}
