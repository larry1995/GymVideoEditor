import { useEffect, useRef, useState } from "react";
import { FolderSync, RefreshCw } from "lucide-react";
import { ApiError, dateTime, problem, read, send } from "./api";
import { External } from "./common";
import type { LibraryStatus } from "./types";

interface SyncProps {
  refreshTracks: () => Promise<void>;
}

interface SyncState {
  status: LibraryStatus | undefined;
  scanning: boolean;
  scan: () => Promise<void>;
  scanError: string;
  pollError: string;
}

function useLibrarySync(refreshTracks: SyncProps["refreshTracks"]): SyncState {
  const [status, setStatus] = useState<LibraryStatus>();
  const [starting, setStarting] = useState(false);
  const [scanError, setScanError] = useState("");
  const [pollError, setPollError] = useState("");
  const previous = useRef<LibraryStatus | null>(null);

  useEffect(() => {
    if (starting) return;
    let active = true;
    let timer: number;
    async function poll() {
      try {
        const next = await read<LibraryStatus>("/music/library");
        if (!active) return;
        setStatus(next);
        const changed = previous.current?.busy || previous.current?.updated !== next.updated;
        if (next.enabled && !next.busy && changed) {
          await refreshTracks();
          if (!active) return;
        }
        previous.current = next;
        setPollError("");
        if (!next.enabled) return;
      } catch (error) {
        if (!active) return;
        if (error instanceof ApiError && error.status === 404) {
          setPollError(
            "Restart VideoEditor to load the shared music service. Use Scan-Music.cmd for a one-time scan.",
          );
          return;
        }
        setPollError(problem(error));
      }
      timer = window.setTimeout(poll, previous.current?.busy ? 2000 : 15000);
    }
    void poll();
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [starting, refreshTracks]);

  async function scan() {
    setStarting(true);
    setScanError("");
    try {
      const next = await send<LibraryStatus>("/music/library/scan", "POST", null);
      previous.current = next.busy ? next : null;
      setStatus(next);
    } catch (error) {
      setScanError(problem(error));
    } finally {
      setStarting(false);
    }
  }

  return { status, scanning: starting || !!status?.busy, scan, scanError, pollError };
}

export function InboxScan({ refreshTracks }: SyncProps) {
  const { status, scanning, scan, scanError, pollError } = useLibrarySync(refreshTracks);
  return (
    <>
      {status?.enabled && (
        <div className="match-note">
          <small>
            将歌曲保存到 <b>Music/Inbox</b>
            {!scanning && (status.message || status.issues.length > 0) && (
              <>
                {" "}
                · <a href="#library">查看扫描详情</a>
              </>
            )}
          </small>
          <button className="text-button" onClick={() => void scan()} disabled={scanning}>
            <RefreshCw size={14} className={scanning ? "spin" : ""} />
            {scanning ? "正在扫描…" : "扫描新歌"}
          </button>
        </div>
      )}
      {(scanError || pollError) && (
        <p className="error" role="alert">
          曲库同步失败 · {scanError || pollError}
        </p>
      )}
    </>
  );
}

export function LibrarySync({ refreshTracks }: SyncProps) {
  const { status, scanning, scan, scanError, pollError } = useLibrarySync(refreshTracks);
  if (!status?.enabled)
    return pollError ? (
      <p className="error" role="alert">
        Shared library unavailable · {pollError}
      </p>
    ) : null;

  return (
    <section className="card library-sync" aria-labelledby="library-sync-title">
      <div className="section-head">
        <div className="actions">
          <h2 id="library-sync-title">
            <FolderSync className="lime" />
            Shared music
          </h2>
          <span className={status.automatic ? "pill local" : "pill"}>
            {status.automatic ? "Auto scan on" : "Manual scan"}
          </span>
        </div>
        <div className="actions">
          {status.navidrome_url && <External href={status.navidrome_url}>Open Navidrome</External>}
          <button className="button" onClick={() => void scan()} disabled={scanning}>
            <RefreshCw className={scanning ? "spin" : ""} />
            {scanning ? "Scanning…" : "Scan now"}
          </button>
        </div>
      </div>
      <div>
        <p>
          Add songs to <b>Music/Inbox</b>. Beets keeps your originals and organizes copies in the
          read-only <b>Music/Library</b> folder.
        </p>
        <small>
          {status.musicbrainz
            ? "MusicBrainz checks song details and duration. Your audio stays local."
            : "Online matching is off. Only local tags and artwork are used."}
        </small>
      </div>
      <div className="library-counts" role="status">
        <span>
          <b>{status.ready.toLocaleString()}</b> ready
        </span>
        <span>
          <b>{status.duplicates.toLocaleString()}</b>{" "}
          {status.duplicates === 1 ? "duplicate" : "duplicates"}
        </span>
        <span className={status.review ? "issue" : ""}>
          <b>{status.review.toLocaleString()}</b> for review
        </span>
        <span className={status.errors ? "issue" : ""}>
          <b>{status.errors.toLocaleString()}</b> {status.errors === 1 ? "error" : "errors"}
        </span>
        <small>
          {status.updated ? "Last scan · " + dateTime(status.updated) : "No completed scans"}
        </small>
      </div>
      {status.message && <p role="status">{status.message}</p>}
      {status.issues.length > 0 && (
        <details>
          <summary className="issue">Recent issues</summary>
          <p>
            Check the title and artist tags in Music/Inbox. Make sure each file plays, then scan again.
          </p>
          <div className="transfer-list">
            {status.issues.map((issue, index) => (
              <div key={issue.name + index}>
                <div className="row between">
                  <b>{issue.name}</b>
                  <span className="pill warn">{issue.state === "review" ? "Review" : "Error"}</span>
                </div>
                <p>{issue.message}</p>
              </div>
            ))}
          </div>
        </details>
      )}
      {scanError && (
        <p className="error" role="alert">
          Couldn’t start a scan · {scanError}
        </p>
      )}
      {pollError && (
        <p className="error" role="alert">
          Couldn’t refresh the library · {pollError}
        </p>
      )}
    </section>
  );
}
