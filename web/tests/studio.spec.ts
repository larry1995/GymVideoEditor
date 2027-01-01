import { expect, test as base } from "@playwright/test";
import { execFileSync, spawn } from "node:child_process";
import { copyFile, mkdir, readFile } from "node:fs/promises";
import { createServer } from "node:http";
import { resolve } from "node:path";
import { createInterface } from "node:readline";

interface StudioFixture {
  url: string;
  folder: string;
  code: string;
}

const test = base.extend<{ studio: StudioFixture }>({
  studio: async ({}, use) => {
    const child = spawn("uv", ["run", "--frozen", "python", "-m", "tests.browser_server"], {
      cwd: resolve(".."),
      windowsHide: true,
      env: {
        ...process.env,
        VIDEOEDITOR_REFRESH: "off",
        VIDEOEDITOR_IMMICH_SYNC: "off",
        VIDEOEDITOR_MUSIC_LIBRARY: "on",
        VIDEOEDITOR_MUSIC_AUTOSCAN: "off",
        VIDEOEDITOR_MUSICBRAINZ: "off",
        VIDEOEDITOR_INCOMING: "",
        VIDEOEDITOR_DATA: "",
        IMMICH_URL: "",
        IMMICH_API_KEY: "",
      },
      stdio: ["pipe", "pipe", "inherit"],
    });
    const closed = new Promise<number | null>((finish, fail) => {
      child.once("error", fail);
      child.once("close", finish);
    });
    const lines = createInterface({ input: child.stdout });
    try {
      const line = await lines[Symbol.asyncIterator]().next();
      if (line.done) throw new Error("The browser fixture exited before reporting its port.");
      const studio = JSON.parse(line.value) as StudioFixture;
      const code = await readFile(resolve(studio.folder, "browser-launch"), "ascii");
      await use({ ...studio, code });
    } finally {
      child.stdin.end();
      lines.close();
      const code = await closed;
      if (code !== 0) throw new Error("Browser fixture exited with status " + code);
    }
  },
});

test("keep studio access confined to the signed-in tab and origin", async ({ page, studio }) => {
  const login = page.waitForResponse(studio.url + "/api/session");
  await page.goto(studio.url + "/launch#" + studio.code + "/studio");
  const response = await login;
  expect(response.status()).toBe(204);
  expect(await response.request().headerValue("origin")).toBe(studio.url);
  expect(await response.headerValue("referrer-policy")).toBe("same-origin");
  await page.waitForURL(studio.url + "/");
  await expect(page.getByLabel("Choose video file")).toBeAttached();
  const received: boolean[] = [];
  const other = createServer((request, response) => {
    const headers = request.headers;
    received.push(Boolean(headers.cookie || headers.authorization || headers["x-videoeditor-session"]));
    response.end();
  });
  await new Promise<void>((resolve) => other.listen(0, "127.0.0.1", resolve));
  try {
    const address = other.address();
    if (!address || typeof address === "string") throw new Error("Missing loopback port");
    await page.evaluate(async (port) => {
      const target = "http://127.0.0.1:" + port + "/api/";
      await fetch(target + "studio", {
        mode: "no-cors",
        credentials: "include",
      });
      await new Promise<void>((resolve) => {
        const image = new Image();
        image.onload = image.onerror = () => resolve();
        image.src = target + "cover";
      });
    }, address.port);
    expect(received).toEqual([false, false]);
    const separate = await page.context().newPage();
    await separate.goto(studio.url);
    expect(await separate.evaluate(() => sessionStorage.getItem("studio") === null)).toBe(true);
    expect(await separate.evaluate(async () => (await fetch("/api/studio")).status)).toBe(401);
  } finally {
    other.close();
  }
});

test("an open Studio shows completed inbox imports with automatic services off", async ({
  page,
  studio,
}) => {
  await page.goto(studio.url + "/launch#" + studio.code + "/studio");
  await expect(page.getByLabel("Choose video file")).toBeAttached();
  const inbox = resolve(studio.folder, "..", "VideoInbox");
  await mkdir(inbox, { recursive: true });
  await copyFile(resolve(studio.folder, "motion.mp4"), resolve(inbox, "Arrival.mp4"));
  const recent = page.getByRole("combobox", { name: "Recent clips" });
  await expect(recent.locator("option", { hasText: "Arrival.mp4" })).toHaveCount(1, { timeout: 60000 });
  await expect(recent).toHaveValue("");
});

test("a cancelled video import ends monitoring and can be retried", async ({ page, studio }) => {
  await page.goto(studio.url + "/launch#" + studio.code + "/studio");
  await page.waitForURL(studio.url + "/");
  const created = page.waitForResponse(studio.url + "/api/clips");
  await page.getByLabel("Choose video file").setInputFiles(resolve(studio.folder, "motion.mp4"));
  const { id } = (await (await created).json()) as { id: string };
  const cancelled = page.waitForResponse(studio.url + "/api/jobs/" + id + "/cancel");
  await page.getByRole("button", { name: "Cancel job" }).click({ timeout: 10000 });
  expect(await (await cancelled).json()).toMatchObject({ status: "cancelled" });
  await expect(page.locator(".processing")).toHaveCount(0);
  await expect(page.getByRole("alert")).toContainText("Cancelled");
  expect(await page.evaluate(() => sessionStorage.getItem("videoeditor-job"))).toBeNull();
  await page.evaluate((jobId) => {
    sessionStorage.setItem("videoeditor-job", JSON.stringify({ id: jobId, kind: "clip" }));
  }, id);
  await page.reload();
  await expect(page.getByRole("alert")).toContainText("Cancelled");
  expect(await page.evaluate(() => sessionStorage.getItem("videoeditor-job"))).toBeNull();
  await expect(page.getByRole("alert").getByRole("button", { name: "Retry" })).toBeEnabled();
  await page.getByRole("button", { name: "Dismiss", exact: true }).click();
  await page.getByText("Local imports to retry (1)").click();
  await expect(page.locator(".transfer-list")).toContainText("Browser upload");
  const retried = page.waitForResponse(studio.url + "/api/jobs/" + id + "/retry");
  await page.locator(".transfer-list").getByRole("button", { name: "Retry" }).click();
  expect((await retried).ok()).toBe(true);
  await expect(page.locator(".preview video")).toBeVisible({ timeout: 90000 });
  await expect(page.getByText("Local imports to retry (1)")).toHaveCount(0);
});

test("renew native playback past 60 seconds, seek and revoke on page exit", async ({
  page,
  studio,
  context,
}) => {
  test.setTimeout(210000);
  const renewals: string[] = [];
  page.on("response", (response) => {
    const request = response.request();
    if (response.url() === studio.url + "/api/playback" && request.method() === "PUT" && response.ok()) {
      renewals.push((request.postDataJSON() as { view: string }).view);
    }
  });
  await page.goto(studio.url + "/launch#" + studio.code + "/studio");
  await page.waitForURL(studio.url + "/");
  await page.getByLabel("Choose video file").setInputFiles(resolve(studio.folder, "motion.mp4"));
  const video = page.locator(".preview video");
  await expect(video).toBeVisible({ timeout: 90000 });
  const mediaURL = () => video.evaluate((el: HTMLVideoElement) => el.src);
  const original = await mediaURL();
  const view = new URL(original).searchParams.get("view");
  const range = (url: string) => context.request.get(url, { headers: { Range: "bytes=4096-4159" } });
  const revoked = async (url: string) =>
    expect.poll(async () => (await range(url)).status(), { timeout: 8000 }).toBe(401);
  const initial = await range(original);
  expect(initial.status()).toBe(206);
  const started = performance.now();
  // Use wall time and the app's unmodified renewal timer. Never renew from the test.
  await page.waitForTimeout(62000);
  expect(performance.now() - started).toBeGreaterThan(60000);
  expect(renewals.filter((item) => item === view).length).toBeGreaterThanOrEqual(3);
  expect((await mediaURL()) === original).toBe(true);
  const late = await range(original);
  expect(late.status()).toBe(206);
  expect(late.headers()["content-range"]).toMatch(/^bytes 4096-4159\//);
  expect((await late.body()).equals(await initial.body())).toBe(true);
  // Count server responses during the native load and seek alone, excluding the explicit probes.
  const rangeCount = async () => (await readFile(resolve(studio.folder, "video-ranges"))).length;
  const before = await rangeCount();
  await video.evaluate((el: HTMLVideoElement) => {
    el.muted = true;
    el.load();
  });
  await expect.poll(() => video.evaluate((el: HTMLVideoElement) => el.readyState)).toBeGreaterThan(0);
  await video.evaluate(async (el: HTMLVideoElement) => {
    el.currentTime = 3;
    await el.play();
  });
  await expect.poll(() => video.evaluate((el: HTMLVideoElement) => el.currentTime)).toBeGreaterThan(3.1);
  expect(await rangeCount()).toBeGreaterThan(before);
  await page.reload();
  await revoked(original);
  const reloaded = await mediaURL();
  expect((await range(reloaded)).status()).toBe(206);
  await page.goto(studio.url + "/api/health");
  await revoked(reloaded);
  await page.goBack();
  await expect(video).toBeVisible();
  const restored = await mediaURL();
  expect((await range(restored)).status()).toBe(206);
  // Back navigation may reload instead of using the cache. Also exercise persisted events in place.
  await page.evaluate(() =>
    window.dispatchEvent(new PageTransitionEvent("pagehide", { persisted: true })),
  );
  await revoked(restored);
  await page.evaluate(() =>
    window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true })),
  );
  await expect.poll(async () => (await mediaURL()) !== restored).toBe(true);
  const resumed = await mediaURL();
  expect((await range(resumed)).status()).toBe(206);
  await page.close();
  await revoked(resumed);
});

test("scan a new MP3 from Music without losing the search or changing the original", async ({
  page,
  studio,
}) => {
  const inbox = resolve(studio.folder, "Music", "Inbox");
  await mkdir(inbox, { recursive: true });
  await page.goto(studio.url + "/launch#" + studio.code + "/music");
  await page.waitForURL(studio.url + "/#music");
  await page.getByRole("button", { name: "本地歌曲" }).click();
  const search = page.getByLabel("搜索匹配歌曲");
  await search.fill("New arrival");
  await expect(page.getByText("搜索结果 · 0 首")).toBeVisible();
  const song = resolve(inbox, "Signal - New arrival.mp3");
  execFileSync(
    "ffmpeg",
    ["-nostdin", "-v", "error", "-i", resolve(studio.folder, "Signal - 150.wav"), song],
    {
      windowsHide: true,
    },
  );
  const original = await readFile(song);
  await page.getByRole("button", { name: "扫描新歌" }).click();
  await expect(page.getByRole("button", { name: "试听 New arrival" })).toBeVisible({ timeout: 30000 });
  await expect(search).toHaveValue("New arrival");
  const [download] = await Promise.all([
    page.waitForEvent("download"),
    page.getByRole("link", { name: "下载 MP3" }).click(),
  ]);
  expect((await readFile(await download.path())).equals(original)).toBeTruthy();
  expect((await readFile(song)).equals(original)).toBeTruthy();
});

test("edit a clip, switch songs, preview and download both output modes", async ({ page, studio }) => {
  const fixture = (name: string) => resolve(studio.folder, name);
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.goto(studio.url + "/launch#" + studio.code + "/studio");
  await page.waitForURL(studio.url + "/");
  await page.getByLabel("Choose video file").setInputFiles(fixture("motion.mp4"));
  await expect(page.getByText("Music matches")).toBeVisible({ timeout: 90000 });
  await expect(page.getByRole("combobox", { name: "Target length" })).toHaveValue("");
  await page
    .getByLabel("Choose local music")
    .setInputFiles([fixture("Signal - 120.wav"), fixture("Signal - 150.wav")]);
  await expect(page.locator(".match")).toHaveCount(2, { timeout: 20000 });
  await page.locator(".match .queue").first().click();
  await page.locator(".match .queue").last().click();
  await page.getByRole("button", { name: "Charts", exact: true }).click();
  await page.getByRole("button", { name: /Local mix/ }).click();
  await expect(page.getByRole("button", { name: "Local only" })).toHaveAttribute("aria-pressed", "true");
  await page.getByRole("button", { name: "Downloadable", exact: true }).click();
  await expect(page.getByText("Find full tracks", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: /Social video/ }).click();
  await expect(page.getByRole("button", { name: "Charts", exact: true })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  const late = page.getByRole("spinbutton", { name: /Song accent seconds for/ }).first();
  await late.fill("100");
  await expect(page.getByText(/Clear the cue for automatic timing/)).toBeVisible();
  await expect(page.locator(".generate")).toBeDisabled();
  await late.fill("");
  await page.getByRole("button", { name: /Local mix/ }).click();
  await expect(page.locator(".generate")).toBeDisabled();
  await page.getByText("I have permission to use this audio").click();
  await page.getByText("Render 2 mixes").click();
  await expect(page.locator(".version")).toHaveCount(2, { timeout: 30000 });
  await page.locator(".version").first().click();
  const [original] = await Promise.all([
    page.waitForEvent("download"),
    page.getByRole("link", { name: "Original sound MP4" }).click(),
  ]);
  expect(original.suggestedFilename()).toMatch(/-OriginalSound\.mp4$/);
  expect((await readFile(await original.path())).length).toBeGreaterThan(10000);
  await page.locator("video").evaluate(async (el: HTMLVideoElement) => {
    el.muted = true;
    await el.play();
  });
  await expect
    .poll(() => page.locator("video").evaluate((el: HTMLVideoElement) => el.currentTime))
    .toBeGreaterThan(0.1);
  await page.getByText("Replace music").click();
  await expect(page.locator(".match")).toHaveCount(1);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole("button", { name: "Discover", exact: true }).click();
  await page.getByText("Add song or CSV").click();
  await page.getByLabel("Song title").fill("Timing reference");
  await page.getByRole("textbox", { name: "Artist", exact: true }).fill("Test signal");
  await page.getByLabel("Song accent (seconds)").fill("20");
  await page.getByRole("button", { name: "Add song", exact: true }).click();
  await expect(page.getByText("Metadata only", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Add to edit", exact: true }).click();
  await page.getByRole("button", { name: /Back to studio/ }).click();
  await page.getByRole("button", { name: /Social video/ }).click();
  await page.getByRole("combobox", { name: "Platform" }).selectOption("YouTube Shorts");
  const cue = page.getByRole("spinbutton", { name: "Song accent seconds for Timing reference" });
  await expect(cue).toHaveValue("20");
  await cue.fill("0");
  await expect(page.locator(".generate")).toBeDisabled();
  await cue.fill("");
  await expect(cue).toHaveValue("");
  await cue.fill("20");
  await expect(page.locator("body")).toHaveJSProperty("scrollWidth", 390);
  await page.getByText("Export video", { exact: true }).click();
  await expect(page.getByText("Sync guide", { exact: true })).toBeVisible({ timeout: 20000 });
  await expect(page.getByRole("link", { name: "Original sound MP4" })).toHaveCount(0);
  const [note] = await Promise.all([
    page.waitForEvent("download"),
    page.getByText("Save guide").click(),
  ]);
  const guide = await readFile(await note.path(), "utf8");
  expect(guide).toContain("YouTube Shorts");
  expect(guide).toContain("Timing reference");
  expect(guide).toContain("no added music");
  const [download] = await Promise.all([
    page.waitForEvent("download"),
    page.getByText("Download MP4").click(),
  ]);
  expect((await readFile(await download.path())).length).toBeGreaterThan(10000);
  await page.getByRole("button", { name: "Discover", exact: true }).click();
  await page.getByRole("searchbox", { name: "Search music" }).fill("Timing reference");
  await page.locator(".track-title").click();
  await page.getByRole("button", { name: "Favorite artist", exact: true }).click();
  await expect(page.getByRole("button", { name: "Unfavorite artist", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Block song", exact: true }).click();
  await expect(page.getByText("No matching tracks")).toBeVisible();
  await page.getByRole("button", { name: "Preferences", exact: true }).first().click();
  await page.getByRole("button", { name: "Phonk", exact: true }).click();
  await page.getByText("Blocked songs (1)").click();
  await page.getByRole("button", { name: "Restore" }).click();
  await page.getByText("Save preferences").click();
  await expect(page.locator(".track-title")).toBeVisible();
  await page.reload();
  await page.getByRole("button", { name: "Preferences", exact: true }).first().click();
  await expect(page.getByRole("button", { name: "Phonk", exact: true })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await page.getByRole("button", { name: "Connect", exact: true }).click();
  await expect(page.getByLabel("Immich API key")).toHaveAttribute("type", "password");
  expect(errors).toEqual([]);
});

test("audition music, compare gym sound, save audio and mix, then link a chart song", async ({
  page,
  studio,
}) => {
  const request = page.request;
  await page.goto(studio.url + "/launch#" + studio.code + "/music");
  await page.waitForURL(studio.url + "/#music");
  const key = await page.evaluate(() => sessionStorage.getItem("studio"));
  if (!key) throw new Error("Missing studio session");
  const headers = { "X-VideoEditor-Session": key, Origin: studio.url };
  const fixture = (name: string) => resolve(studio.folder, name);
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const score = fixture("Composer - Original.flac");
  execFileSync(
    "ffmpeg",
    [
      "-nostdin",
      "-v",
      "error",
      "-i",
      fixture("Signal - 120.wav"),
      "-metadata",
      "genre=Phonk;AI Music",
      score,
    ],
    { windowsHide: true },
  );
  const bytes = await readFile(score);
  const uploaded = await request.post(studio.url + "/api/audio", {
    headers,
    multipart: { file: { name: "Composer - Original.flac", mimeType: "audio/flac", buffer: bytes } },
  });
  expect(uploaded.ok()).toBeTruthy();
  const listing = await request.post(studio.url + "/api/metadata", {
    headers,
    data: {
      song: { title: "Chart test", artist: "Test artist", genres: ["Pop"] },
      listing: { platform: "Test chart", rank: 1, url: null },
    },
  });
  expect(listing.ok()).toBeTruthy();
  const [id] = (await listing.json()) as string[];
  const original = await request.get(studio.url + "/api/tracks/" + id + "/original", { headers });
  expect(original.status()).toBe(404);
  await page.reload();
  const button = (name: string) => page.getByRole("button", { name, exact: true });
  await button("试听 Original").click();
  const audio = page.locator(".listen audio");
  await expect.poll(() => audio.evaluate((el: HTMLAudioElement) => el.currentTime)).toBeGreaterThan(0.1);
  await button("暂停试听").click();
  const [master] = await Promise.all([
    page.waitForEvent("download"),
    page.getByText("下载 FLAC", { exact: true }).click(),
  ]);
  expect((await readFile(await master.path())).equals(bytes)).toBeTruthy();
  const [mp3] = await Promise.all([
    page.waitForEvent("download"),
    page.getByText("下载 MP3", { exact: true }).click(),
  ]);
  expect(mp3.suggestedFilename()).toMatch(/\.mp3$/);
  expect((await readFile(await mp3.path())).length).toBeGreaterThan(10000);
  await page.getByLabel("导入训练视频").setInputFiles(fixture("motion.mp4"));
  await expect(page.getByLabel("训练视频预览")).toBeVisible({ timeout: 90000 });
  await button("开始试听").click();
  await expect(button("暂停试听")).toBeVisible();
  await button("原声").click();
  await expect(audio).toHaveJSProperty("muted", true);
  await button("配乐").click();
  await expect(audio).toHaveJSProperty("muted", false);
  await button("暂停试听").click();
  const render = button("合成并下载配乐 MP4");
  await expect(render).toBeDisabled();
  await page.getByRole("checkbox").check();
  const [video] = await Promise.all([page.waitForEvent("download", { timeout: 30000 }), render.click()]);
  expect(video.suggestedFilename()).toMatch(/\.mp4$/);
  expect((await readFile(await video.path())).length).toBeGreaterThan(10000);
  await expect(page.getByText("下载原声版 MP4", { exact: true })).toBeVisible();
  await button("AI Music Matching").click();
  await expect(button("选择 Chart test")).toBeVisible();
  await expect(render).toHaveCount(0);
  await expect(page.getByText("下载 MP3", { exact: true })).toHaveCount(0);
  await button("关联本地音频").click();
  await page.getByLabel("Choose local music").setInputFiles(fixture("Signal - 150.wav"));
  await page.getByRole("button", { name: "Close", exact: true }).click();
  await expect(button("试听 Chart test")).toBeVisible();
  await expect(page.getByRole("checkbox")).not.toBeChecked();
  const [linked] = await Promise.all([
    page.waitForEvent("download"),
    page.getByText("下载 WAV", { exact: true }).click(),
  ]);
  expect(
    (await readFile(await linked.path())).equals(await readFile(fixture("Signal - 150.wav"))),
  ).toBeTruthy();
  for (const width of [320, 390, 768, 1365]) {
    await page.setViewportSize({ width, height: 844 });
    await expect(page.locator("body")).toHaveJSProperty("scrollWidth", width);
  }
  expect(errors).toEqual([]);
});

test("show the last camera frame after resuming inside a long VFR hold", async ({ page, studio }) => {
  const clip = resolve(studio.folder, "reordered.mov");
  execFileSync(
    "ffmpeg",
    [
      "-nostdin",
      "-loglevel",
      "error",
      "-f",
      "lavfi",
      "-i",
      "color=blue:s=192x108:r=60:d=6",
      "-vf",
      "drawbox=color=red:t=fill:enable='eq(n,359)',select='lt(t,5)+eq(n,359)'",
      "-fps_mode",
      "vfr",
      "-c:v",
      "libx264",
      "-bf",
      "3",
      "-g",
      "20",
      "-sc_threshold",
      "0",
      clip,
    ],
    { windowsHide: true },
  );
  await page.goto(studio.url + "/launch#" + studio.code + "/studio");
  await page.waitForURL(studio.url + "/");
  await page.getByLabel("Choose video file").setInputFiles(clip);
  const video = page.locator(".preview video");
  await expect(video).toBeVisible({ timeout: 90000 });
  await video.evaluate((el: HTMLVideoElement) => {
    el.muted = true;
    el.load();
  });
  await expect.poll(() => video.evaluate((el: HTMLVideoElement) => el.duration)).toBeCloseTo(6, 3);
  const color = () =>
    video.evaluate((el: HTMLVideoElement) => {
      const canvas = document.createElement("canvas");
      const draw = canvas.getContext("2d");
      if (!draw) throw new Error("Cannot read the test frame.");
      draw.drawImage(el, 0, 0, 4, 4);
      const [red, , blue] = draw.getImageData(2, 2, 1, 1).data;
      return red > 180 ? "red" : blue > 180 ? "blue" : "unpainted";
    });
  const seek = async (time: number) => {
    await video.evaluate((el: HTMLVideoElement, target: number) => {
      el.pause();
      el.currentTime = target;
    }, time);
    await expect
      .poll(() => video.evaluate((el: HTMLVideoElement) => (el.seeking ? -1 : el.currentTime)), {
        timeout: 15000,
      })
      .toBeCloseTo(time, 1);
  };
  await expect.poll(color, { timeout: 15000 }).toBe("blue");
  await seek(5.995);
  await expect.poll(color).toBe("red");
  await seek(5.1);
  await expect.poll(color).toBe("blue");
  await video.evaluate((el: HTMLVideoElement) => el.play());
  await expect
    .poll(
      async () => {
        const settled = await video.evaluate((el: HTMLVideoElement) => el.ended && !el.seeking);
        return settled ? color() : "moving";
      },
      { timeout: 15000 },
    )
    .toBe("red");
  await video.evaluate((el: HTMLVideoElement) => el.play());
  await expect.poll(() => video.evaluate((el: HTMLVideoElement) => el.currentTime)).toBeLessThan(3);
  await expect.poll(color).toBe("blue");
});
