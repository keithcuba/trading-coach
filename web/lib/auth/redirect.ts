/** Where to go after sign-in when nothing (or nothing safe) was asked for. */
export const DEFAULT_AFTER_SIGN_IN = "/settings/accounts";

/**
 * The redirect_url the proxy put on /sign-in, if it is a same-site path.
 * Anything that could leave the site (absolute URLs, "//host", "/\host",
 * control characters) falls back to the default: no open redirect.
 */
export function safeRedirectPath(value: unknown): string {
  if (typeof value !== "string" || value.length > 512) return DEFAULT_AFTER_SIGN_IN;
  if (!value.startsWith("/") || value.startsWith("//") || value.startsWith("/\\")) return DEFAULT_AFTER_SIGN_IN;
  if (/[\u0000-\u001f\u007f\\]/.test(value)) return DEFAULT_AFTER_SIGN_IN;
  try {
    const url = new URL(value, "http://same.invalid");
    if (url.origin !== "http://same.invalid") return DEFAULT_AFTER_SIGN_IN;
    // Judge the normalised path (dot-segments resolved), not just the raw input:
    // "/.//evil.example" normalises to "//evil.example".
    const decoded = decodeURIComponent(url.pathname).toLowerCase();
    for (const p of [url.pathname, decoded]) {
      if (p.startsWith("//") || p.startsWith("/\\") || p.includes("\\")) return DEFAULT_AFTER_SIGN_IN;
    }
    if (decoded === "/sign-in" || decoded.startsWith("/sign-in/")) return DEFAULT_AFTER_SIGN_IN;
    return `${url.pathname}${url.search}${url.hash}`;
  } catch {
    return DEFAULT_AFTER_SIGN_IN;
  }
}
