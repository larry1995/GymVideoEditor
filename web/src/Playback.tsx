import { useEffect, useRef, useState } from "react";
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
  const sought = useRef<HTMLVideoElement | null>(null);
  const request = useRef<{ video: HTMLVideoElement; time: number; retried: boolean } | null>(null);
  if (!stream) return <span role="status">Loading video…</span>;
  if ("error" in stream) return <p role="alert">{stream.error}</p>;
  return (
    <video
      {...props}
      src={stream.url}
      onSeeking={(event) => {
        const video = event.currentTarget;
        const time = video.currentTime;
        const prior = request.current;
        if (video.seeking && !(prior?.video === video && prior.retried)) {
          request.current = { video, time, retried: false };
        }
        props.onSeeking?.(event);
      }}
      onSeeked={(event) => {
        const video = event.currentTarget;
        const target = request.current;
        // A backward seek from the last VFR sample can land at EOF or zero in WebKit.
        if (
          target?.video === video &&
          !target.retried &&
          !video.seeking &&
          video.paused &&
          target.time > 0.1 &&
          target.time < video.duration - 0.1 &&
          (video.ended || video.currentTime === 0)
        ) {
          request.current = { ...target, retried: true };
          video.currentTime = target.time;
          return;
        }
        if (!video.seeking) request.current = null;
        if (!video.seeking && video.currentTime > 0 && video.currentTime < video.duration - 0.01) {
          sought.current = video;
        }
        props.onSeeked?.(event);
      }}
      onEnded={(event) => {
        const video = event.currentTarget;
        props.onEnded?.(event);
        if (
          sought.current !== video ||
          video.seeking ||
          !video.ended ||
          !Number.isFinite(video.duration)
        ) {
          return;
        }
        sought.current = null;
        // WebKit can leave the preceding picture on screen after seeking into a long VFR hold.
        // Paint the last sample, then restore the native ended state so Play starts at zero.
        video.addEventListener(
          "seeked",
          () => {
            requestAnimationFrame(() => {
              const atEnd = Math.abs(video.duration - video.currentTime) < 0.01;
              if (atEnd && video.paused && !video.ended && !video.seeking) {
                video.currentTime = video.duration;
              }
            });
          },
          { once: true },
        );
        video.currentTime = Math.max(0, video.duration - 0.002);
      }}
    />
  );
}

export function StudioAudio({ src, ...props }: ComponentPropsWithRef<"audio"> & { src: string }) {
  const stream = usePlayback(src);
  if (!stream) return null;
  if ("error" in stream) return <p role="alert">{stream.error}</p>;
  return <audio {...props} src={stream.url} />;
}
