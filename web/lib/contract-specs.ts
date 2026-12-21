/**
 * Tick size and tick value per supported root, for the risk page's preview only.
 * The engine's table (engine/src/coach_engine/contracts.py) is the source of truth;
 * lib/risk.test.ts checks this copy against it. Values are in hundredths (0.25 -> 25)
 * so the preview's arithmetic is exact.
 */
export type ContractSpec = { tickSize: number; tickValue: number };

export const CONTRACT_SPECS: Record<string, ContractSpec> = {
  ES: { tickSize: 25, tickValue: 1250 },
  MES: { tickSize: 25, tickValue: 125 },
  NQ: { tickSize: 25, tickValue: 500 },
  MNQ: { tickSize: 25, tickValue: 50 },
  YM: { tickSize: 100, tickValue: 500 },
  MYM: { tickSize: 100, tickValue: 50 },
  RTY: { tickSize: 10, tickValue: 500 },
  M2K: { tickSize: 10, tickValue: 50 },
  CL: { tickSize: 1, tickValue: 1000 },
  MCL: { tickSize: 1, tickValue: 100 },
  GC: { tickSize: 10, tickValue: 1000 },
  MGC: { tickSize: 10, tickValue: 100 },
};
