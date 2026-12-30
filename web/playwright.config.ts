import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "./tests",
  timeout: 120000,
  workers: 1,
  use: {
    channel: "chrome",
    screenshot: "only-on-failure",
  },
});
