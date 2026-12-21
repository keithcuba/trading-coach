import { requireTrader } from "@/lib/auth";
import { trimNumeric } from "@/lib/risk";
import { RiskForm } from "./risk-form";

export const metadata = { title: "Risk plan · Trading Coach" };

export default async function RiskPage() {
  const trader = await requireTrader();
  return (
    <main>
      <h1>Risk plan</h1>
      <p>
        Your risk on a trade is 1R. Your reports measure every win and loss against it, and against the target you trade
        for.
      </p>
      <RiskForm
        saved={{
          basis: trader.riskPerTradeUsd === null && trader.statedStopPts !== null ? "points" : "usd",
          riskPerTradeUsd: trimNumeric(trader.riskPerTradeUsd),
          statedStopPts: trimNumeric(trader.statedStopPts),
          rewardR: trimNumeric(trader.rewardR),
        }}
      />
    </main>
  );
}
