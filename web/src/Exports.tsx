import { StudioVideo } from "./Playback";
import {
  Check,
  ChevronRight,
  CloudUpload,
  Download,
  FileText,
  Film,
  Music2,
  Repeat2,
  Volume2,
} from "lucide-react";
import { canRetry, clock, dateTime, percent, stopped, stopReason } from "./api";
import { ClearState, External } from "./common";
import type { Dashboard, Edit } from "./types";

export function Exports({
  state,
  active,
  select,
  replace,
  studio,
  deliver,
  connect,
}: {
  state: Dashboard;
  active: string | null;
  select: (id: string) => void;
  replace: (edit: Edit) => void;
  studio: () => void;
  deliver: (edit: string, retryId: string | null) => void;
  connect: () => void;
}) {
  const current = state.edits.find((e) => e.id === active) ?? state.edits[0];
  const verified = current?.sha256 && current.original_sha256;
  const base = current ? "/api/exports/" + current.id : "";
  const sent = state.transfers.items.find(
    (t) => t.direction === "return" && t.resource === current?.id,
  )?.job;
  const albums = state.immich.albums;
  return (
    <div className="page">
      <div className="heading">
        <h1>Exports</h1>
        <button className="button" onClick={studio}>
          <Film />
          Studio
        </button>
      </div>
      {!current ? (
        <section className="card">
          <ClearState
            title="No finished edits yet"
            text="Render a clip in the studio to compare and download versions here."
          >
            <button className="button primary" onClick={studio}>
              Open studio
              <ChevronRight />
            </button>
          </ClearState>
        </section>
      ) : (
        <div className="export-grid">
          <section className="card finished">
            {verified ? (
              <StudioVideo
                controls
                playsInline
                key={current.id}
                src={base + "/video"}
                preload="metadata"
              />
            ) : (
              <p role="status">
                VideoEditor cannot verify this older export because it has no saved checksum. Render it
                again from the source clip to preview, download or send it to Immich.
              </p>
            )}
            <div className="finished-details stack">
              <div>
                <div className="row between">
                  <span className={verified ? "pill local" : "pill"}>
                    {verified ? (
                      <>
                        <Check size={13} /> Ready
                      </>
                    ) : (
                      "Render again"
                    )}
                  </span>
                  <small>{dateTime(current.created)}</small>
                </div>
                <h2>{current.title || "Original sound"}</h2>
                <p>
                  {[
                    current.artist,
                    current.mode === "social" ? "Social · " + current.platform : "Local mix",
                    clock(current.cut.duration),
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </p>
              </div>
              <div className="actions">
                {verified && (
                  <a className="button primary" download href={base + "/download"}>
                    <Download />
                    {current.mode === "local" ? "Download mix" : "Download MP4"}
                  </a>
                )}
                {verified && current.mode === "local" && (
                  <a className="button" download href={base + "/original-sound"}>
                    <Volume2 />
                    Original sound MP4
                  </a>
                )}
                <button className="button" onClick={() => replace(current)}>
                  <Repeat2 />
                  {verified ? "Replace music" : "Open cut in Studio"}
                </button>
                {!verified ? null : !albums ? (
                  <button className="button" onClick={connect}>
                    <CloudUpload />
                    Connect Immich
                  </button>
                ) : sent?.status === "done" ? (
                  <External href={albums.address + "/albums/" + albums.edited}>
                    <Check />
                    Saved in Gym_Edited
                  </External>
                ) : sent && stopped(sent) && !canRetry(sent) ? null : (
                  <button
                    className="button"
                    disabled={!!sent && !canRetry(sent)}
                    onClick={() => deliver(current.id, sent?.id ?? null)}
                  >
                    <CloudUpload />
                    {sent && canRetry(sent)
                      ? "Retry sending to Gym_Edited"
                      : sent
                        ? "Sending to Immich · " + percent(sent.progress)
                        : "Send to Gym_Edited"}
                  </button>
                )}
              </div>
              {sent && stopped(sent) && <p className="error">{stopReason(sent)}</p>}
              <div className="detail-block stack">
                <div className="row between">
                  <h3>{current.mode === "social" ? "Sync guide" : "Mix details"}</h3>
                  <a className="text-button" href={base + "/sync"} download>
                    <FileText size={15} />
                    Save guide
                  </a>
                </div>
                <div className="timeboxes">
                  <div>
                    <small>Video accent</small>
                    <b>{clock(current.cut.focus)}</b>
                  </div>
                  <div>
                    <small>Song start</small>
                    <b>{current.track_id ? clock(current.sync.start) : "—"}</b>
                  </div>
                  <div>
                    <small>Song accent</small>
                    <b>{current.sync.accent !== null ? clock(current.sync.accent) : "Unknown"}</b>
                  </div>
                </div>
                <p className="music-credit">{current.sync.instructions}</p>
                <small>
                  {current.sync.method}
                  {current.duck ? " · Automatic ducking" : ""}
                </small>
                {current.source_url && <External href={current.source_url}>Open song source</External>}
              </div>
            </div>
          </section>
          <section className="card versions">
            <div className="section-head">
              <h2>Versions</h2>
              <small>{state.edits.length} total</small>
            </div>
            {state.edits.map((edit) => {
              const clip = state.clips.find((c) => c.id === edit.clip_id);
              return (
                <button
                  key={edit.id}
                  className="version"
                  aria-pressed={current.id === edit.id}
                  onClick={() => select(edit.id)}
                >
                  <span className="version-icon">
                    {edit.mode === "local" ? <Music2 /> : <Volume2 />}
                  </span>
                  <span>
                    <b>{edit.title || "Original sound"}</b>
                    <small>
                      {clip?.name} · {clock(edit.cut.duration)}
                    </small>
                    <small>
                      {edit.mode === "local" ? "Local mix" : edit.platform + " · guide"} ·{" "}
                      {dateTime(edit.created)}
                    </small>
                  </span>
                  <ChevronRight size={17} />
                </button>
              );
            })}
          </section>
        </div>
      )}
    </div>
  );
}
