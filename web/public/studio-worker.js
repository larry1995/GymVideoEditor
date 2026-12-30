// @ts-check
/// <reference lib="webworker" />
const worker = /** @type {ServiceWorkerGlobalScope & typeof self} */ (self);

// Ask only the requesting tab. Never persist the key or put it in a media URL.
/** @param {Request} request @param {string} clientId @returns {Promise<Response>} */
async function media(request, clientId) {
  const client = await worker.clients.get(clientId);
  if (!client) return new Response(null, { status: 401 });
  const channel = new MessageChannel();
  /** @type {string | null} */
  const key = await new Promise((resolve) => {
    const timer = setTimeout(() => resolve(null), 5000);
    channel.port1.onmessage = (event) => {
      clearTimeout(timer);
      resolve(event.data);
    };
    client.postMessage("studio-session", [channel.port2]);
  });
  channel.port1.close();
  if (!key) return new Response(null, { status: 401 });
  const headers = new Headers(request.headers);
  headers.set("X-VideoEditor-Session", key);
  return fetch(request, { headers, mode: "same-origin", credentials: "omit", redirect: "error" });
}

// Browser download attributes bypass service workers. A single-use navigation lets the
// server's attachment headers drive a native download without buffering the movie in JS.
/** @type {Map<string, {url: URL, clientId: string}>} */
const downloads = new Map();
worker.addEventListener("message", (event) => {
  if (!event.source || !("id" in event.source) || event.origin !== worker.location.origin) return;
  const url = new URL(event.data.download, worker.location.origin);
  if (url.origin !== worker.location.origin || !url.pathname.startsWith("/api/")) return;
  const path = "/download/" + crypto.randomUUID();
  downloads.set(path, { url, clientId: event.source.id });
  setTimeout(() => downloads.delete(path), 10000);
  event.ports[0].postMessage(path);
});

worker.addEventListener("fetch", (event) => {
  const { request, clientId } = event;
  const url = new URL(request.url);
  if (url.origin !== worker.location.origin) return;
  if (request.method === "DELETE" && url.pathname === "/api/playback") {
    // Let the worker finish revoking the grant after the page has gone away.
    const release = fetch(request, { signal: null, keepalive: true });
    event.waitUntil(release);
    event.respondWith(release);
    return;
  }
  if (request.method !== "GET") return;
  if (request.mode === "navigate") {
    const download = downloads.get(url.pathname);
    if (download) {
      downloads.delete(url.pathname);
      event.respondWith(media(new Request(download.url), download.clientId));
    }
  } else if (
    url.pathname.startsWith("/api/") &&
    clientId &&
    ["audio", "video", "image"].includes(request.destination)
  ) {
    event.respondWith(media(request, clientId));
  }
});
