import { z } from "zod";

export const ACCOUNT_KINDS = ["live", "eval", "sim"] as const;
export const DRAWDOWN_TYPES = ["eod", "intraday_trailing"] as const;

export const ACCOUNT_KIND_LABELS: Record<(typeof ACCOUNT_KINDS)[number], string> = {
  live: "Live",
  eval: "Prop evaluation",
  sim: "Sim",
};
export const DRAWDOWN_TYPE_LABELS: Record<(typeof DRAWDOWN_TYPES)[number], string> = {
  eod: "End of day",
  intraday_trailing: "Intraday trailing",
};

const blankToNull = (v: unknown) => (typeof v === "string" && v.trim() === "" ? null : v);
// "$2,000" -> "2000". Money stays a decimal string all the way to Postgres numeric.
const cleanMoney = (v: unknown) => (typeof v === "string" ? v.trim().replace(/^\$/, "").replaceAll(",", "") : v);

export const accountInput = z
  .object({
    externalName: z
      .string()
      .trim()
      .min(1, "Enter the account name as it appears in your platform's export.")
      .max(100, "Keep the name under 100 characters."),
    kind: z.enum(ACCOUNT_KINDS, { error: "Choose live, prop evaluation or sim." }),
    commissionPerSide: z.preprocess(
      cleanMoney,
      z
        .string({ error: "Enter the commission per contract, per side (e.g. 0.35)." })
        .regex(/^\d{1,5}(\.\d{1,4})?$/, "Enter the commission per contract, per side (e.g. 0.35), up to 4 decimals."),
    ),
    drawdownLimit: z.preprocess(
      (v) => blankToNull(cleanMoney(v)),
      z
        .string()
        .regex(/^\d{1,9}(\.\d{1,2})?$/, "Enter the drawdown limit in dollars (e.g. 2000).")
        .refine((s) => Number(s) > 0, "The drawdown limit must be more than $0.")
        .nullable(),
    ),
    drawdownType: z.preprocess(
      blankToNull,
      z.enum(DRAWDOWN_TYPES, { error: "Choose end of day or intraday trailing." }).nullable(),
    ),
  })
  .superRefine((a, ctx) => {
    if (a.drawdownLimit !== null && a.drawdownType === null) {
      ctx.addIssue({ code: "custom", path: ["drawdownType"], message: "Choose a drawdown type for this limit." });
    }
    if (a.drawdownLimit === null && a.drawdownType !== null) {
      ctx.addIssue({ code: "custom", path: ["drawdownLimit"], message: "Enter the drawdown limit, or clear the drawdown type." });
    }
  });

export type AccountInput = z.infer<typeof accountInput>;
export type FieldErrors = Partial<Record<keyof AccountInput | "form", string>>;
export type ParseResult = { ok: true; data: AccountInput } | { ok: false; errors: FieldErrors };

export function parseAccountForm(formData: FormData): ParseResult {
  const raw = Object.fromEntries(
    ["externalName", "kind", "commissionPerSide", "drawdownLimit", "drawdownType"].map((k) => [k, formData.get(k) ?? undefined]),
  );
  const result = accountInput.safeParse(raw);
  if (result.success) return { ok: true, data: result.data };
  const errors: FieldErrors = {};
  for (const issue of result.error.issues) {
    const key = issue.path[0] as keyof FieldErrors;
    errors[key] ??= issue.message;
  }
  return { ok: false, errors };
}

/** "0.3500" -> "0.35", "0.3950" -> "0.395": numeric columns come back zero-padded. */
export function formatCommission(value: string): string {
  const [whole, frac = ""] = value.split(".");
  return `${whole}.${frac.replace(/0+$/, "").padEnd(2, "0")}`;
}
