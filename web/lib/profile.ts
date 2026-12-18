import { z } from "zod";
import { PLATFORMS, type Platform } from "@/db/enums";
import { COMMISSION_RE, blankToNull, cleanMoney } from "./accounts";

export { PLATFORMS };

export const PLATFORM_LABELS: Record<Platform, string> = {
  tradovate: "Tradovate",
  ninjatrader: "NinjaTrader",
  rithmic: "Rithmic (R | Trader Pro)",
  other: "Other",
};

export const DEFAULT_TZ = "America/New_York";

/** True for a time zone name the runtime knows (IANA, e.g. America/Chicago). */
export function isTimeZone(tz: string): boolean {
  if (!/^[A-Za-z][A-Za-z0-9_+\-/]{0,63}$/.test(tz)) return false;
  try {
    new Intl.DateTimeFormat("en-US", { timeZone: tz });
    return true;
  } catch {
    return false;
  }
}

/** The time zones offered in the profile form: US zones first, then every other IANA zone. */
export function timeZoneOptions(): string[] {
  const us = ["America/New_York", "America/Chicago", "America/Denver", "America/Phoenix", "America/Los_Angeles"];
  const all = Intl.supportedValuesOf("timeZone");
  return [...us, ...all.filter((z) => !us.includes(z))];
}

export const profileInput = z.object({
  tz: z
    .string({ error: "Choose your time zone." })
    .trim()
    .refine(isTimeZone, "Choose your time zone from the list."),
  platform: z.preprocess(blankToNull, z.enum(PLATFORMS, { error: "Choose your platform from the list." }).nullable()),
  defaultCommissionPerSide: z.preprocess(
    (v) => blankToNull(cleanMoney(v)),
    z
      .string()
      .regex(COMMISSION_RE, "Enter the default commission per contract, per side (e.g. 0.35), up to 4 decimals.")
      .nullable(),
  ),
});

export type ProfileInput = z.infer<typeof profileInput>;
export type ProfileErrors = Partial<Record<keyof ProfileInput | "form", string>>;

export function parseProfileForm(
  formData: FormData,
): { ok: true; data: ProfileInput } | { ok: false; errors: ProfileErrors } {
  const raw = Object.fromEntries(
    ["tz", "platform", "defaultCommissionPerSide"].map((k) => [k, formData.get(k) ?? undefined]),
  );
  const result = profileInput.safeParse(raw);
  if (result.success) return { ok: true, data: result.data };
  const errors: ProfileErrors = {};
  for (const issue of result.error.issues) {
    const key = issue.path[0] as keyof ProfileErrors;
    errors[key] ??= issue.message;
  }
  return { ok: false, errors };
}
