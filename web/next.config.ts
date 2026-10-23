import type { NextConfig } from "next";

const config: NextConfig = {
  poweredByHeader: false,
  devIndicators: false,
  // Keep browser checks/builds separate from a developer's running server.
  distDir: process.env.WEB_OUTPUT_DIR || ".next",
};
export default config;
