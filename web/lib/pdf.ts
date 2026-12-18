/**
 * Print a page of this app to PDF with a headless Chromium (Playwright).
 *
 * The browser visits APP_ORIGIN (never an origin taken from the request, which
 * a client controls) with the requester's cookies, so it sees exactly what the
 * requester sees, and every request to another origin is aborted.
 *
 * Chromium: PDF_CHROMIUM_PATH, else PW_CHROMIUM_PATH, else Playwright's own
 * download. Serverless hosts need a Chromium build of their own (see README).
 */
import type { Browser } from "playwright-core";

export function appOrigin(env: Record<string, string | undefined> = process.env): string {
  const origin = env.APP_ORIGIN || `http://127.0.0.1:${env.PORT || "3000"}`;
  return new URL(origin).origin;
}

export function chromiumPath(env: Record<string, string | undefined> = process.env): string | undefined {
  return env.PDF_CHROMIUM_PATH || env.PW_CHROMIUM_PATH || undefined;
}

export type PrintCookie = { name: string; value: string };

export async function printToPdf(path: string, cookies: PrintCookie[]): Promise<Buffer> {
  const origin = appOrigin();
  const { chromium } = await import("playwright-core");
  let browser: Browser | null = null;
  try {
    browser = await chromium.launch({ executablePath: chromiumPath(), headless: true });
    const context = await browser.newContext({ javaScriptEnabled: true });
    if (cookies.length > 0) {
      await context.addCookies(cookies.map((c) => ({ name: c.name, value: c.value, url: origin })));
    }
    const page = await context.newPage();
    await page.route("**/*", (route) =>
      new URL(route.request().url()).origin === origin ? route.continue() : route.abort(),
    );
    const res = await page.goto(new URL(path, origin).toString(), { waitUntil: "load", timeout: 30_000 });
    if (!res || !res.ok()) throw new Error(`print page answered ${res?.status() ?? "nothing"}`);
    await page.locator("article.report footer").waitFor({ timeout: 15_000 });
    await page.emulateMedia({ media: "print" });
    return await page.pdf({ format: "Letter", printBackground: true, margin: { top: "0.6in", bottom: "0.6in", left: "0.6in", right: "0.6in" } });
  } finally {
    await browser?.close();
  }
}
