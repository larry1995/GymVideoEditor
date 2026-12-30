import { useEffect, useRef, useState, type ReactNode } from "react";
import { ArrowDownToLine, ArrowUpRight, Check, Disc3, Heart, Music2, Plus, X } from "lucide-react";
import { percent } from "./api";
import type { Match, MusicActions, Track } from "./types";

export function Dialog({
  title,
  close,
  children,
}: {
  title: string;
  close: () => void;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const el = ref.current;
    el?.showModal();
    return () => el?.close();
  }, []);
  return (
    <dialog
      ref={ref}
      aria-label={title}
      onCancel={close}
      onClick={(event) => {
        if (event.target === ref.current) close();
      }}
    >
      <div className="modal-inner">
        <div className="modal-title">
          <h2>{title}</h2>
          <button className="icon" onClick={close} aria-label="Close">
            <X />
          </button>
        </div>
        {children}
      </div>
    </dialog>
  );
}

export function External({ href, children }: { href: string; children: ReactNode }) {
  return (
    <a className="external" href={href} target="_blank" rel="noopener noreferrer">
      {children}
      <ArrowUpRight size={14} />
    </a>
  );
}

export function Cover({ track }: { track: Track }) {
  const link = track.sources.find(
    (c) => c.platform.includes("Apple") || c.platform.includes("iTunes"),
  )?.url;
  if (link && track.artwork && !track.local_cover)
    return (
      <a
        className="cover-link"
        aria-label={"Open " + track.title + " on Apple Music"}
        target="_blank"
        rel="noreferrer"
        href={link}
      >
        <Artwork track={track} />
      </a>
    );
  return <Artwork track={track} />;
}

export function Artwork({ track }: { track: Track }) {
  const [failed, setFailed] = useState<string | null>(null);
  const artwork = track.local_cover ?? track.artwork;
  if (artwork && artwork !== failed) {
    return (
      <img
        className="cover"
        src={artwork}
        loading="lazy"
        referrerPolicy="no-referrer"
        alt=""
        onError={() => setFailed(artwork)}
      />
    );
  }
  return (
    <div className={"cover cover-" + (parseInt(track.id.slice(0, 2), 16) % 5)}>
      {track.local ? <Music2 /> : <Disc3 />}
    </div>
  );
}

export function SignalBars({
  values,
  position,
  focus,
  marks,
  onSeek,
  label,
}: {
  values: number[];
  position: number;
  focus: number | null;
  marks: number[];
  onSeek: (position: number) => void;
  label: string;
}) {
  const count = Math.min(145, values.length);
  const bars = Array.from({ length: count }, (_, i) => {
    const group = values.slice(
      Math.floor((i * values.length) / count),
      Math.floor(((i + 1) * values.length) / count),
    );
    return Math.max(...group);
  });
  return (
    <div
      className="wave"
      aria-label={label}
      role="slider"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={Math.round(100 * position)}
      tabIndex={0}
      onKeyDown={(event) => {
        if (event.key === "ArrowRight" || event.key === "ArrowLeft") {
          event.preventDefault();
          onSeek(Math.min(1, Math.max(0, position + (event.key === "ArrowRight" ? 0.01 : -0.01))));
        }
      }}
      onClick={(event) => {
        const rect = event.currentTarget.getBoundingClientRect();
        onSeek((event.clientX - rect.left) / rect.width);
      }}
    >
      {bars.map((n, i) => (
        <i
          key={i}
          className={i / count < position ? "played" : ""}
          style={{ height: percent(Math.max(0.04, n)) }}
        />
      ))}
      {marks.map((v, i) => (
        <span key={i} className="marker" style={{ left: percent(v) }} />
      ))}
      {focus !== null && <span className="marker focus" style={{ left: percent(focus) }} />}
      <span className="marker cursor" style={{ left: percent(position) }} />
    </div>
  );
}

export function TrackRow({
  track,
  actions,
  rank,
  match,
  compact,
}: {
  track: Track;
  actions: MusicActions;
  rank?: number | null;
  match?: Match;
  compact?: boolean;
}) {
  const selected = actions.selected.includes(track.id);
  const favorite = track.artist !== null && actions.prefs.artists.includes(track.artist);
  return (
    <div className={"track-row" + (compact ? " compact" : "") + (selected ? " chosen" : "")}>
      {rank !== undefined && <span className="rank">{rank ? String(rank).padStart(2, "0") : "–"}</span>}
      <Cover track={track} />
      <button className="track-title" onClick={() => actions.inspect(track)} title={track.title}>
        <strong>{track.title}</strong>
        <span>
          {track.download && (
            <ArrowDownToLine className="track-download" size={13} aria-label="Full track available" />
          )}
          {track.local && track.origin && (
            <Check className="track-download" size={13} aria-label="In Library" />
          )}
          {track.artist || "Artist unavailable"}
          {!compact && track.album && " · " + track.album}
        </span>
      </button>
      {match && (
        <button
          className="score"
          title="How this score was calculated"
          onClick={() => actions.inspect(track)}
        >
          {match.score.toFixed(0)}
          <small>/100</small>
        </button>
      )}
      {!compact && (
        <div className="track-data">
          <span>{track.bpm ? track.bpm + " BPM" : (track.genres[0] ?? "—")}</span>
          <small>
            {track.local
              ? track.library_format || "Local file"
              : track.lossless
                ? (track.download ? "MP3 · " : "") + track.lossless.format
                : track.download
                  ? "Full track available"
                  : track.local_name
                    ? "File missing"
                    : track.sources[0]?.platform}
          </small>
        </div>
      )}
      {compact && track.local && !match && <span className="pill local">Local</span>}
      {track.artist && (
        <button
          className={"icon heart" + (favorite ? " active" : "")}
          onClick={() => actions.favorite(track.artist!)}
          title={(favorite ? "Unfavorite " : "Favorite ") + track.artist}
          aria-pressed={favorite}
        >
          <Heart size={17} fill={favorite ? "currentColor" : "none"} />
        </button>
      )}
      <button
        onClick={() => actions.toggle(track)}
        className={"icon queue" + (selected ? " active" : "")}
        title={(selected ? "Remove from edit " : "Add to edit ") + track.title}
        aria-pressed={selected}
      >
        {selected ? <Check size={17} /> : <Plus size={18} />}
      </button>
    </div>
  );
}

export function ClearState({
  title,
  text,
  children,
}: {
  title: string;
  text: string;
  children?: ReactNode;
}) {
  return (
    <div className="empty">
      <h3>{title}</h3>
      <p>{text}</p>
      {children}
    </div>
  );
}
