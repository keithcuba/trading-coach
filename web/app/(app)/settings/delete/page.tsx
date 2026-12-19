import { requireTrader } from "@/lib/auth";
import { CONFIRM_WORD } from "./confirm";
import { DeleteForm } from "./delete-form";

export const metadata = { title: "Delete all data · Trading Coach" };

export default async function DeleteAllPage() {
  await requireTrader();
  return (
    <main>
      <h1>Delete all data</h1>
      <p>
        This permanently deletes your account and everything in it: your profile, accounts, uploads, fills, reports,
        plans and share links. Shared links stop working. It can&apos;t be undone.
      </p>
      <DeleteForm confirmWord={CONFIRM_WORD} />
    </main>
  );
}
