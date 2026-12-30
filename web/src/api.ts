import type { Job, Stage } from "./types";

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

async function receive<T>(path: string, options: RequestInit): Promise<T> {
  const response = await fetch("/api" + path, options);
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
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}
export function upload<T>(path: string, file: File): Promise<T> {
  const data = new FormData();
  data.append("file", file);
  return receive<T>(path, { method: "POST", body: data });
}
export async function monitor(jobId: string, progress: (value: Stage) => void): Promise<string[]> {
  for (;;) {
    const job = await read<Job>("/jobs/" + jobId);
    if (job.status === "error") throw new Error(job.message);
    if (job.status === "done") return job.results;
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
