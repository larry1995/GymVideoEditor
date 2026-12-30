import { useEffect, useState } from "react";
import type { ComponentPropsWithRef } from "react";
import { problem, send } from "./api";

type Stream = { source: string; url: string } | { source: string; error: string };

// Native media requests may bypass the page's service worker, including byte-range seeks.
function usePlayback(source: string): Stream | undefined {
  const [stream, setStream] = useState<Stream>();
  useEffect(() => {
    let active: string | undefined;
    let timeout: number | undefined;
    function release(view: string) {
      void send<boolean>("/playback", "DELETE", { source, view }).catch(() =>
        console.warn("Preview release failed. The server will expire the grant."),
      );
    }
    async function renew(view: string) {
      if (active !== view) return;
      try {
        await send<boolean>("/playback", "PUT", { source, view });
        if (active !== view) {
          release(view);
          return;
        }
        setStream({ source, url: source + "?view=" + view });
        timeout = window.setTimeout(() => void renew(view), 25000);
      } catch (error) {
        if (active === view) setStream({ source, error: problem(error) });
      }
    }
    function start() {
      active = crypto.randomUUID();
      setStream(undefined);
      void renew(active);
    }
    function stop() {
      window.clearTimeout(timeout);
      if (active) release(active);
      active = undefined;
    }
    function restore(event: PageTransitionEvent) {
      if (event.persisted && !active) start();
    }
    window.addEventListener("pagehide", stop);
    window.addEventListener("pageshow", restore);
    start();
    return () => {
      window.removeEventListener("pagehide", stop);
      window.removeEventListener("pageshow", restore);
      stop();
    };
  }, [source]);
  return stream?.source === source ? stream : undefined;
}

export function StudioVideo({ src, ...props }: ComponentPropsWithRef<"video"> & { src: string }) {
  const stream = usePlayback(src);
  if (!stream) return <span role="status">Loading video…</span>;
  if ("error" in stream) return <p role="alert">{stream.error}</p>;
  return <video {...props} src={stream.url} />;
}

export function StudioAudio({ src, ...props }: ComponentPropsWithRef<"audio"> & { src: string }) {
  const stream = usePlayback(src);
  if (!stream) return null;
  if ("error" in stream) return <p role="alert">{stream.error}</p>;
  return <audio {...props} src={stream.url} />;
}
