import { defineConfig, devices } from "@playwright/test";
import studio from "./playwright.config";

export default defineConfig({
  ...studio,
  use: {
    ...devices["iPhone 13"],
    browserName: "webkit",
    locale: "zh-CN",
    reducedMotion: "reduce",
    screenshot: "only-on-failure",
  },
});
