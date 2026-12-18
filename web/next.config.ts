import type { NextConfig } from "next";
import { MAX_REQUEST_BYTES } from "./lib/upload-limits";

const nextConfig: NextConfig = {
  // pg is a Node-only driver; keep it out of the server bundle.
  serverExternalPackages: ["pg"],
  experimental: {
    // Upload actions carry the CSVs: allow what the worker allows (lib/upload-limits.ts).
    serverActions: { bodySizeLimit: MAX_REQUEST_BYTES },
    // The proxy buffers request bodies; past this cap it would cut an upload short.
    proxyClientMaxBodySize: MAX_REQUEST_BYTES,
  },
};

export default nextConfig;
