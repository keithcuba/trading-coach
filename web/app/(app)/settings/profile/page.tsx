import { formatCommission } from "@/lib/accounts";
import { requireTrader } from "@/lib/auth";
import { timeZoneOptions } from "@/lib/profile";
import { ProfileForm } from "./profile-form";

export const metadata = { title: "Profile · Trading Coach" };

export default async function ProfilePage() {
  const trader = await requireTrader();
  return (
    <main>
      <h1>Profile</h1>
      <p>These settings apply to all of your accounts.</p>
      <ProfileForm
        timeZones={timeZoneOptions()}
        values={{
          tz: trader.tz,
          platform: trader.platform ?? "",
          defaultCommissionPerSide: trader.defaultCommissionPerSide
            ? formatCommission(trader.defaultCommissionPerSide)
            : "",
        }}
      />
    </main>
  );
}
