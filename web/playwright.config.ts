import { defineConfig, devices } from '@playwright/test';

// The server is started externally (`make e2e` builds the web app and runs the
// backend in mock mode on :8000). Override with CHORUS_BASE_URL if needed.
export default defineConfig({
  testDir: './e2e',
  timeout: 60_000,
  expect: { timeout: 10_000 },
  fullyParallel: false,
  retries: 0,
  reporter: 'list',
  use: {
    baseURL: process.env.CHORUS_BASE_URL ?? 'http://localhost:8000',
    viewport: { width: 1440, height: 900 },
    trace: 'retain-on-failure',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'], viewport: { width: 1440, height: 900 } } }],
});
