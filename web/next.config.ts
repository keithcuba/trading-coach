import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // Node-only packages (the pg driver, Playwright for PDFs); keep them out of the server bundle.
  serverExternalPackages: ["pg", "playwright-core"],
  // e2e serves `next dev` on 127.0.0.1; without this, dev blocks its own HMR
  // and client resources for that host and pages never hydrate. Dev only.
  allowedDevOrigins: ["127.0.0.1"],
};

export default nextConfig;
