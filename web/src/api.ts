import type { Job } from "./types";

// Native media requests need the same tab's credentials, including after a worker restart.
navigator.serviceWorker?.addEventListener("message", (event: MessageEvent) => {
  if (event.source !== navigator.serviceWorker.controller) return;
  if (event.data === "studio-session") {
    event.ports[0].postMessage(sessionStorage.getItem("studio"));
  }
});

export function downloadFile(path: string): void {
  const worker = navigator.serviceWorker.controller;
  if (!worker) throw new Error("Reopen VideoEditor.cmd to download files.");
  const channel = new MessageChannel();
  channel.port1.onmessage = (event: MessageEvent<string>) => {
    channel.port1.close();
    location.assign(event.data);
  };
  worker.postMessage({ download: path }, [channel.port2]);
}

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

async function receive<T>(path: string, options: RequestInit): Promise<T> {
  const headers = new Headers(options.headers);
  const key = sessionStorage.getItem("studio");
  if (key) headers.set("X-VideoEditor-Session", key);
  const response = await fetch("/api" + path, {
    ...options,
    headers,
    credentials: "omit",
    mode: "same-origin",
    redirect: "error",
  });
  if (!response.ok) {
    const data = await response.text();
    const detail: unknown = data.startsWith("{")
      ? (JSON.parse(data) as { detail?: unknown }).detail
      : data;
    throw new ApiError(
      response.status,
      typeof detail === "string" ? detail : path + " returned " + response.status,
    );
  }
  return response.json() as Promise<T>;
}

export function read<T>(path: string): Promise<T> {
  return receive<T>(path, { method: "GET" });
}
export function send<T>(path: string, method: "POST" | "PUT" | "DELETE", payload: unknown): Promise<T> {
  return receive<T>(path, {
    method,
    keepalive: method === "DELETE" && path === "/playback",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}
export function upload<T>(path: string, file: File): Promise<T> {
  const data = new FormData();
  data.append("file", file);
  return receive<T>(path, { method: "POST", body: data });
}
export function stopped(job: Job): boolean {
  return job.status === "error" || job.status === "cancelled";
}
export function canRetry(job: Job): boolean {
  return stopped(job) && job.retryable;
}
export function stopReason(job: Job): string {
  if (job.status !== "cancelled" || job.message.startsWith("Cancelled")) return job.message;
  return job.message ? "Cancelled · " + job.message : "Cancelled";
}
export async function monitor(jobId: string, progress: (value: Job) => void): Promise<Job> {
  for (;;) {
    const job = await read<Job>("/jobs/" + jobId);
    if (stopped(job) || job.status === "done") return job;
    progress(job);
    await new Promise<void>((resolve) => window.setTimeout(resolve, 600));
  }
}

export const clock = (seconds: number): string => {
  const value = Math.round(seconds * 100) / 100;
  return (
    String(Math.floor(value / 60)).padStart(2, "0") + ":" + (value % 60).toFixed(2).padStart(5, "0")
  );
};
export const dateTime = (date: string): string =>
  new Date(date).toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
export const percent = (level: number): string => Math.round(level * 100) + "%";
export const videoCount = (count: number): string => count + (count === 1 ? " video" : " videos");
export const problem = (error: unknown): string =>
  error instanceof Error ? error.message : String(error);
export const flip = <T>(items: T[], item: T): T[] =>
  items.includes(item) ? items.filter((v) => v !== item) : [...items, item];
