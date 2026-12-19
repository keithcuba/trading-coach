/**
 * Find the signed numbers in an engine display string ("netted −$2,009", "+$290",
 * "−3.50 pt") so the report can keep each one on a single line.
 *
 * A browser may break a line between a sign and a "$" (both are line-break class PR
 * in UAX #14), and at the space of " pt", so "netted −" could end one line and
 * "$2,009" start the next. The report wraps each match in a no-wrap span; the
 * text itself is unchanged (no invisible characters for copy, search or tests).
 * Nothing is formatted here: the strings are the engine's.
 */
export type AmountPart = { text: string; amount: boolean };

// A Unicode minus, an en dash or a plus sign, or an ASCII hyphen right before "$";
// then an optional "$", the digits, and an optional unit that follows without a break.
const SIGNED = /(?:[\u2212\u2013+]|-(?=\$))\$?\d+(?:,\d{3})*(?:\.\d+)?(?: pt\b|%|R\b|:1)?/g;

export function splitAmounts(text: string): AmountPart[] {
  const parts: AmountPart[] = [];
  let last = 0;
  for (const m of text.matchAll(SIGNED)) {
    const at = m.index;
    if (at > last) parts.push({ text: text.slice(last, at), amount: false });
    parts.push({ text: m[0], amount: true });
    last = at + m[0].length;
  }
  if (last < text.length) parts.push({ text: text.slice(last), amount: false });
  return parts;
}
