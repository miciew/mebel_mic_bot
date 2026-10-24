import { defineConfig, devices } from "@playwright/test";
import { resolve } from "node:path";

const python =
  process.env.E2E_PYTHON ??
  resolve(
    "..",
    ".venv",
    process.platform === "win32" ? "Scripts/python.exe" : "bin/python",
  );
export default defineConfig({
  testDir: "./e2e",
  workers: 1,
  fullyParallel: false,
  timeout: 45_000,
  expect: { timeout: 12_000 },
  reporter: [["list"]],
  use: {
    baseURL: "http://127.0.0.1:3100",
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    ...devices["Desktop Chrome"],
  },
  webServer: [
    {
      command: `"${python}" -X utf8 ../tests/web_api_fixture.py`,
      url: "http://127.0.0.1:8011/api/health",
      timeout: 60_000,
      reuseExistingServer: false,
    },
    {
      command: "npm run dev -- --port 3100",
      url: "http://127.0.0.1:3100",
      timeout: 120_000,
      reuseExistingServer: false,
      env: {
        NEXT_PUBLIC_API_BASE_URL: "http://127.0.0.1:8011",
        API_INTERNAL_BASE_URL: "http://127.0.0.1:8011",
        NEXT_TELEMETRY_DISABLED: "1",
        WEB_OUTPUT_DIR: ".next-e2e",
      },
    },
  ],
});
