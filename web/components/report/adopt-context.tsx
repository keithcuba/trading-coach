"use client";

import { createContext, useContext, type ReactNode } from "react";

/**
 * Connects the report's Adopt checkboxes (inside the playbook) to the adopt
 * form (app/(app)/reports/[id]/adopt-panel.tsx) without changing the report
 * body: each checkbox joins the form through the HTML `form` attribute, and
 * starts checked when its rule is in the current plan adopted from this report.
 */
type AdoptState = { formId: string; adopted: readonly string[] };

const AdoptContext = createContext<AdoptState | null>(null);

export function AdoptProvider({ formId, adopted, children }: AdoptState & { children: ReactNode }) {
  return <AdoptContext.Provider value={{ formId, adopted }}>{children}</AdoptContext.Provider>;
}

export function useAdopt(): AdoptState | null {
  return useContext(AdoptContext);
}
