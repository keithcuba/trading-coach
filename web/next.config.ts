import type { NextConfig } from "next";
import { MAX_REQUEST_BYTES } from "./lib/upload-limits";

const nextConfig: NextConfig = {
  // Node-only packages (the pg driver, Playwright for PDFs); keep them out of the server bundle.
  serverExternalPackages: ["pg", "playwright-core"],
  // e2e serves `next dev` on 127.0.0.1; without this, dev blocks its own HMR
  // and client resources for that host and pages never hydrate. Dev only.
  allowedDevOrigins: ["127.0.0.1"],
  experimental: {
    // Upload actions carry the CSVs: allow what the worker allows (lib/upload-limits.ts).
    serverActions: { bodySizeLimit: MAX_REQUEST_BYTES },
    // The proxy buffers request bodies; past this cap it would cut an upload short.
    proxyClientMaxBodySize: MAX_REQUEST_BYTES,
  },
};

export default nextConfig;
