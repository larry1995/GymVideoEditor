import { StudioVideo } from "./Playback";
import { useEffect, useRef, useState, type ChangeEvent } from "react";
import {
  ArrowRight,
  AudioLines,
  Check,
  ChevronDown,
  CircleHelp,
  Cloud,
  Crosshair,
  Film,
  HardDrive,
  Headphones,
  Library,
  ListMusic,
  MonitorPlay,
  Music2,
  Plus,
  Radio,
  Shuffle,
  Smartphone,
  Sparkles,
  Upload,
  Video,
  Volume2,
  X,
} from "lucide-react";
import {
  canRetry,
  clock,
  dateTime,
  percent,
  problem,
  read,
  stopped,
  stopReason,
  videoCount,
} from "./api";
import { ClearState, Cover, External, SignalBars, TrackRow } from "./common";
import { Trending } from "./Music";
import {
  exercises,
  platforms,
  type Aspect,
  type Clip,
  type Dashboard,
  type Job,
  type Matches,
  type Mode,
  type MusicActions,
  type Platform,
  type Pool,
  type Settings,
  type Track,
} from "./types";

export interface Output {
  mode: Mode;
  aspect: Aspect;
  platform: Platform;
  duck: boolean;
  permission: boolean;
  music_volume: number;
}
export const initialOutput: Output = {
  mode: "social",
  aspect: "source",
  platform: "Instagram Reels",
  duck: true,
  permission: false,
  music_volume: 0.65,
};

interface StudioProps {
  clip: Clip | undefined;
  state: Dashboard;
  tracks: Track[];
  actions: MusicActions;
  settings: Settings;
  configure: (settings: Settings) => void;
  output: Output;
  setOutput: (next: Output) => void;
  choose: (clip: Clip | undefined) => void;
  importVideo: (file: File) => void;
  retryImport: ((id: string) => void) | null;
  receiveClips: (clips: Clip[]) => void;
  discover: (source: string) => void;
  matches: Matches | undefined;
  matchError: string;
  pool: Pool;
  setPool: (pool: Pool) => void;
  rotate: () => void;
  render: () => void;
  selected: Track[];
  cues: Record<string, number | null>;
  setCues: (cues: Record<string, number | null>) => void;
}

function VideoPicker({
  importVideo,
  immich,
}: {
  importVideo: (file: File) => void;
  immich: () => void;
}) {
  const [drag, setDrag] = useState(false);
  const file = useRef<HTMLInputElement>(null);
  return (
    <section
      className={"uploader" + (drag ? " drag" : "")}
      aria-label="Import a training video"
      onDragOver={(e) => {
        e.preventDefault();
        setDrag(true);
      }}
      onDragLeave={() => setDrag(false)}
      onDrop={(e) => {
        e.preventDefault();
        setDrag(false);
        const clip = e.dataTransfer.files[0];
        if (clip) importVideo(clip);
      }}
    >
      <div className="hero-content">
        <div className="eyebrow">
          <span className="bar-icon">
            <i />
            <i />
            <i />
            <i />
            <i />
          </span>{" "}
          Beat sync
        </div>
        <h2>Start a new edit</h2>
        <p>Drop a training video here to find music that matches your lift.</p>
        <div className="hero-actions">
          <button className="button primary" onClick={() => file.current?.click()}>
            <Upload />
            Upload video
          </button>
          <button className="button glass" onClick={immich}>
            <Cloud />
            From Immich
          </button>
        </div>
        <small>MP4, MOV, M4V, MKV, AVI or WebM</small>
      </div>
      <input
        hidden
        type="file"
        accept="video/*,.mkv,.avi,.m4v"
        ref={file}
        aria-label="Choose video file"
        onChange={(e) => {
          const item = e.target.files?.[0];
          if (item) importVideo(item);
          e.target.value = "";
        }}
      />
    </section>
  );
}

function ClipPanel({
  clip,
  settings,
  configure,
  choose,
  matches,
}: Pick<StudioProps, "settings" | "configure" | "choose" | "matches"> & { clip: Clip }) {
  const video = useRef<HTMLVideoElement>(null);
  const [time, setTime] = useState(0);
  const a = clip.analysis;
  const focus = settings.focus ?? a.focus;
  const seek = (seconds: number) => {
    if (video.current) video.current.currentTime = seconds;
    setTime(seconds);
  };
  const manual = settings.keep_start !== null;
  return (
    <section className="card preview">
      <div className="section-head">
        <h3>
          <Video size={17} />
          <span className="truncate">{clip.name}</span>
        </h3>
        <button className="text-button" onClick={() => choose(undefined)}>
          Change clip
        </button>
      </div>
      <StudioVideo
        ref={video}
        controls
        playsInline
        preload="metadata"
        src={"/api/clips/" + clip.id + "/preview"}
        onTimeUpdate={(e) => setTime(e.currentTarget.currentTime)}
      />
      <div className="timeline">
        <div className="row between">
          <small>
            Motion · {clock(time)} / {clock(a.duration)}
          </small>
          <button
            className="text-button"
            onClick={() =>
              configure({ ...settings, focus: Math.min(a.duration - 0.05, Number(time.toFixed(2))) })
            }
          >
            <Crosshair size={15} />
            Mark accent
          </button>
        </div>
        <SignalBars
          values={a.motion}
          position={time / a.duration}
          focus={focus / a.duration}
          marks={a.reps.map((r) => r.lockout / a.duration)}
          onSeek={(value) => seek(value * a.duration)}
          label="Seek video by motion"
        />
        <div className="row between">
          <button className="timejump" onClick={() => seek(focus)}>
            {settings.focus !== null ? "Your accent" : a.focus_kind} · {clock(focus)}
          </button>
          {settings.focus !== null && (
            <button className="text-button" onClick={() => configure({ ...settings, focus: null })}>
              Reset
            </button>
          )}
          <small>{a.has_audio ? "Gym audio on" : "No source audio"}</small>
        </div>
      </div>
      <div className="analysis-summary">
        <div>
          <small>Exercise</small>
          <b>{settings.exercise ?? a.exercise}</b>
        </div>
        <div>
          <small>Est. reps</small>
          <b>{a.reps.length || "Unclear"}</b>
        </div>
        <div>
          <small>Motion</small>
          <b>{a.speed < 0.35 ? "Slow" : a.speed < 0.65 ? "Moderate" : "Fast"}</b>
        </div>
        <div>
          <small>Est. intensity</small>
          <b>{percent(settings.intensity ?? a.intensity)}</b>
        </div>
      </div>
      <details className="adjust">
        <summary>Review set and timing</summary>
        <p>
          {a.atmosphere} · Pose visible in {percent(a.pose_coverage)} of sampled frames. Intensity is a
          visual and audio estimate.
        </p>
        <div className="stamp-list">
          {a.reps.map((r, i) => (
            <button key={i} onClick={() => seek(r.start)}>
              Rep {i + 1} · {clock(r.start)}
            </button>
          ))}
        </div>
        <div className="form-grid">
          <label>
            Exercise
            <select
              value={settings.exercise ?? ""}
              onChange={(e) =>
                configure({ ...settings, exercise: (e.target.value || null) as Settings["exercise"] })
              }
            >
              <option value="">Auto · {a.exercise}</option>
              {exercises.map((ex) => (
                <option key={ex}>{ex}</option>
              ))}
            </select>
          </label>
          <label>
            Intensity
            <select
              value={settings.intensity ?? ""}
              onChange={(e) =>
                configure({ ...settings, intensity: e.target.value ? Number(e.target.value) : null })
              }
            >
              <option value="">Auto · {percent(a.intensity)}</option>
              <option value="0.3">Light</option>
              <option value="0.6">Moderate</option>
              <option value="0.9">High</option>
            </select>
          </label>
        </div>
        <label className="check">
          <input
            type="checkbox"
            checked={manual}
            onChange={(e) =>
              configure({
                ...settings,
                keep_start: e.target.checked ? a.protected_start : null,
                keep_end: e.target.checked ? a.protected_end : null,
              })
            }
          />
          Set protected range manually
        </label>
        {manual && (
          <div className="form-grid">
            <label>
              Start (seconds)
              <input
                type="number"
                min="0"
                max={a.duration}
                step="0.01"
                value={settings.keep_start ?? 0}
                onChange={(e) => configure({ ...settings, keep_start: Number(e.target.value) })}
              />
            </label>
            <label>
              End (seconds)
              <input
                type="number"
                min="0"
                max={a.duration}
                step="0.01"
                value={settings.keep_end ?? a.duration}
                onChange={(e) => configure({ ...settings, keep_end: Number(e.target.value) })}
              />
            </label>
          </div>
        )}
        <p>{matches?.cut.note ?? a.note}</p>
      </details>
    </section>
  );
}

const filterLabels: Record<Pool, string> = {
  all: "All songs",
  local: "Local only",
  trending: "Charts",
  downloads: "Downloadable",
};
const matchFilters: Record<Mode, Pool[]> = {
  social: ["all", "local", "trending"],
  local: ["local", "downloads"],
};

function MatchesPanel({
  matches,
  actions,
  tracks,
  discover,
  pool,
  setPool,
  rotate,
  matchError,
  output,
}: Pick<
  StudioProps,
  "matches" | "tracks" | "actions" | "discover" | "pool" | "setPool" | "rotate" | "matchError" | "output"
>) {
  return (
    <section className="card trending matches">
      <div className="section-head">
        <h2>
          <Sparkles className="lime" />
          Music matches
        </h2>
        <button className="text-button" onClick={rotate}>
          <Shuffle size={15} />
          New picks
        </button>
      </div>
      <div className="segmented">
        {matchFilters[output.mode].map((key) => (
          <button key={key} aria-pressed={pool === key} onClick={() => setPool(key)}>
            {filterLabels[key]}
          </button>
        ))}
      </div>
      <div className="chart-list">
        {matches?.matches.map((m) => {
          const track = tracks.find((t) => t.id === m.track.id);
          return (
            track && (
              <div className="match" key={track.id}>
                <TrackRow track={track} match={m} compact actions={actions} />
                <button className="reasons" onClick={() => actions.inspect(track)}>
                  {track.local ? <HardDrive size={12} /> : <Radio size={12} />}
                  {track.local ? "Local" : track.download ? "Downloadable" : "Social"} ·{" "}
                  {m.factors
                    .slice(0, 2)
                    .map((f) => f.reason)
                    .join(" · ")}
                </button>
              </div>
            )
          );
        })}
      </div>
      {matchError && <p className="error">{matchError}</p>}
      {!matches && !matchError && <p>Scoring tracks…</p>}
      {matches?.matches.length === 0 && (
        <ClearState
          title="No more eligible tracks"
          text={
            pool === "local" || pool === "downloads"
              ? "Find a full track long enough for this cut or import your own recording."
              : "Change the filter, reset picks or import more music."
          }
        >
          {output.mode === "local" && (
            <button className="button" onClick={() => discover("downloads")}>
              Find full tracks
            </button>
          )}
          <button className="button" onClick={() => setPool(pool)}>
            Reset picks
          </button>
        </ClearState>
      )}
      <div className="row between footnote">
        <small>
          <CircleHelp size={13} />
          Tap a score for details
        </small>
        <button
          className="text-button"
          onClick={() => discover(output.mode === "local" ? "downloads" : "")}
        >
          {output.mode === "local" ? "Full tracks" : "Browse all"}
          <ArrowRight size={14} />
        </button>
      </div>
    </section>
  );
}

function OutputPanel({
  output,
  setOutput,
  settings,
  configure,
  matches,
}: Pick<StudioProps, "output" | "setOutput" | "settings" | "configure" | "matches">) {
  const local = output.mode === "local";
  function changeDuration(event: ChangeEvent<HTMLSelectElement>) {
    configure({ ...settings, target: event.target.value ? Number(event.target.value) : null });
  }
  return (
    <section className="card output">
      <div className="section-head">
        <h2>
          <Film size={20} />
          Export settings
        </h2>
        {matches && <small>Cut length · {clock(matches.cut.duration)}</small>}
      </div>
      <div className="modes">
        <button
          className={!local ? "mode selected" : "mode"}
          onClick={() => setOutput({ ...output, mode: "social" })}
          aria-pressed={!local}
        >
          <Smartphone />
          <span>
            <b>Social video</b>
            <small>Original audio + sync guide</small>
          </span>
          <i>{!local && <Check size={13} />}</i>
        </button>
        <button
          className={local ? "mode selected" : "mode"}
          onClick={() => setOutput({ ...output, mode: "local" })}
          aria-pressed={local}
        >
          <Headphones />
          <span>
            <b>Local mix</b>
            <small>Embed your own music</small>
          </span>
          <i>{local && <Check size={13} />}</i>
        </button>
      </div>
      <div className="format">
        {!local && (
          <label>
            Platform
            <select
              value={output.platform}
              onChange={(e) => setOutput({ ...output, platform: e.target.value as Platform })}
            >
              {platforms.map((p) => (
                <option key={p}>{p}</option>
              ))}
            </select>
          </label>
        )}
        <label>
          Frame
          <select
            value={output.aspect}
            onChange={(e) => setOutput({ ...output, aspect: e.target.value as Aspect })}
          >
            <option value="source">Original</option>
            <option value="portrait">9:16 portrait</option>
          </select>
        </label>
        <label>
          Target length
          <select value={settings.target ?? ""} onChange={changeDuration}>
            <option value="">Full clip</option>
            {[15, 20, 30, 45, 60, 75, 90].map((length) => (
              <option key={length} value={length}>
                {length} sec
              </option>
            ))}
          </select>
        </label>
      </div>
      {local && (
        <div className="audio-config">
          <label>
            <span className="row">
              <Volume2 size={15} /> Music volume · {percent(output.music_volume)}
            </span>
            <input
              type="range"
              min="0.05"
              max="1"
              step="0.05"
              value={output.music_volume}
              onChange={(e) => setOutput({ ...output, music_volume: Number(e.target.value) })}
            />
          </label>
          <label className="check">
            <input
              type="checkbox"
              checked={output.duck}
              onChange={(e) => setOutput({ ...output, duck: e.target.checked })}
            />
            Duck music for loud gym sounds
          </label>
          <label className="check">
            <input
              type="checkbox"
              checked={output.permission}
              onChange={(e) => setOutput({ ...output, permission: e.target.checked })}
            />
            I have permission to use this audio
          </label>
        </div>
      )}
      <p className="hint">
        {settings.target === null
          ? "Full clip keeps every exercise, rep and pause."
          : "Check every rep before shortening. Use Full clip for multiple exercises."}
        {settings.target !== null && matches && " " + matches.cut.note}
      </p>
    </section>
  );
}

function Queue({
  clip,
  selected,
  actions,
  output,
  render,
  cues,
  setCues,
  matches,
  matchError,
}: Pick<
  StudioProps,
  "clip" | "selected" | "actions" | "output" | "render" | "cues" | "setCues" | "matches" | "matchError"
>) {
  const local = output.mode === "local";
  const unavailable = local && selected.some((t) => !t.local);
  const tooShort =
    local && selected.some((t) => t.duration !== null && t.duration < (matches?.cut.duration ?? 0));
  const cueFor = (track: Track) => (Object.hasOwn(cues, track.id) ? cues[track.id] : track.cue);
  const invalidCue =
    matches &&
    selected.find((t) => {
      const cue = cueFor(t);
      if (cue === null) return false;
      const start = cue - matches.cut.focus;
      return start < 0 || (t.duration !== null && start + matches.cut.duration > t.duration + 0.001);
    });
  const disabled =
    !matches ||
    !clip ||
    !!matchError ||
    !!invalidCue ||
    (local && (!selected.length || unavailable || tooShort || !output.permission));
  const label =
    selected.length > 1
      ? local
        ? "Render " + selected.length + " mixes"
        : "Export with " + selected.length + " guides"
      : local
        ? "Render mix"
        : "Export video";
  return (
    <section className="card queue-card">
      <div className="section-head">
        <h2>
          <ListMusic />
          Selected music <small>{selected.length}/5</small>
        </h2>
        <button className="text-button" onClick={() => actions.importAudio(null)}>
          <Plus size={15} />
          Import audio
        </button>
      </div>
      {selected.length === 0 && (
        <p className="queue-tip">
          <Music2 size={18} />
          {local
            ? "Select local recordings for your mix."
            : "Choose songs for sync guides, or export with original sound only."}
        </p>
      )}
      {selected.map((t) => (
        <div className="queue-item" key={t.id}>
          <Cover track={t} />
          <button className="track-title" onClick={() => actions.inspect(t)}>
            <strong>{t.title}</strong>
            <span>
              {t.local ? "Local audio" : t.download ? "Downloadable" : "Social only"} ·{" "}
              {t.artist || "Unknown"}
            </span>
            {local && !t.local && (
              <span className="queue-action">
                {t.download ? "Review & download" : "Link local audio"}
              </span>
            )}
          </button>
          <label className="cue">
            Cue (s)
            <input
              aria-label={"Song accent seconds for " + t.title}
              type="number"
              step="0.01"
              min="0"
              placeholder="Auto"
              value={cueFor(t) ?? ""}
              onChange={(e) =>
                setCues({ ...cues, [t.id]: e.target.value ? Number(e.target.value) : null })
              }
            />
          </label>
          <button className="icon" title={"Deselect " + t.title} onClick={() => actions.toggle(t)}>
            <X />
          </button>
        </div>
      ))}
      {local &&
        selected.map(
          (t) =>
            t.origin &&
            t.local && (
              <small className="music-terms" key={t.id}>
                <External href={t.origin.terms}>{t.title} · Usage terms</External>
                {t.origin.notice}
              </small>
            ),
        )}
      {selected.length > 0 && (
        <small className="cue-tip">
          Enter the song accent to align with your lift
          {matches ? " at " + clock(matches.cut.focus) + " in the edit" : ""}. Clear it for automatic
          timing.
        </small>
      )}
      {invalidCue && matches && (
        <p className="error">
          {invalidCue.title} needs a cue at or after {clock(matches.cut.focus)} with enough music for the
          full cut. Clear the cue for automatic timing.
        </p>
      )}
      {unavailable && (
        <p className="error">
          Open a song to download or link its recording. Choose Social video to add music in the
          platform’s editor.
        </p>
      )}
      {tooShort && <p className="error">One recording is shorter than the protected cut.</p>}
      <button className="button primary generate" disabled={disabled} onClick={render}>
        <MonitorPlay />
        {clip ? label : "Upload a video to export"}
        <ArrowRight />
      </button>
    </section>
  );
}

function LocalImports({
  retry,
  clips,
  receiveClips,
}: {
  retry: (id: string) => void;
  clips: Clip[];
  receiveClips: (clips: Clip[]) => void;
}) {
  const [items, setItems] = useState<Job[]>([]);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    async function refresh() {
      try {
        const jobs = await read<Job[]>("/jobs");
        if (!active) return;
        const local = jobs.filter((job) => job.kind === "browser" || job.kind === "inbox");
        setItems(local.filter(canRetry));
        setError("");
        const known = new Set(clips.map((clip) => clip.id));
        if (local.some((job) => job.status === "done" && !known.has(job.results[0]))) {
          const studio = await read<Dashboard>("/studio");
          if (active && studio.clips.some((clip) => !known.has(clip.id))) receiveClips(studio.clips);
        }
      } catch (err) {
        if (active) setError(problem(err));
      }
    }
    void refresh();
    const timer = window.setInterval(() => void refresh(), 9000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [clips, receiveClips]);
  if (error) return <p className="error">{error}</p>;
  if (!items.length) return null;
  return (
    <details className="immich-sync">
      <summary>Local imports to retry ({items.length})</summary>
      <div className="transfer-list">
        {items.map((job) => (
          <div key={job.id}>
            <div className="row between">
              <b>
                {job.kind === "inbox" ? "Video inbox" : "Browser upload"} · Attempt {job.attempt}
              </b>
              <button className="text-button" onClick={() => retry(job.id)}>
                Retry
              </button>
            </div>
            <p>{stopReason(job)}</p>
          </div>
        ))}
      </div>
    </details>
  );
}

export function Studio(props: StudioProps) {
  const { clip, state, actions, choose, importVideo, tracks, discover } = props;
  const sync = state.transfers;
  const importing = sync.items.filter(
    (t) => t.direction === "import" && ["running", "queued"].includes(t.job.status),
  ).length;
  const needsReview = sync.items.some((t) => stopped(t.job));
  return (
    <div className="page">
      <div className="heading">
        <h1>Editing studio</h1>
        <div className="actions">
          {state.clips.length > 0 && (
            <label className="recents">
              <Library size={17} />
              <select
                value={clip?.id ?? ""}
                aria-label="Recent clips"
                onChange={(e) => choose(state.clips.find((c) => c.id === e.target.value))}
              >
                <option value="">New clip</option>
                {state.clips.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name}
                  </option>
                ))}
              </select>
              <ChevronDown size={14} />
            </label>
          )}
          <button className="button" onClick={() => actions.importAudio(null)}>
            <AudioLines />
            Import music
          </button>
        </div>
      </div>
      {props.retryImport && (
        <LocalImports retry={props.retryImport} clips={state.clips} receiveClips={props.receiveClips} />
      )}
      {state.immich.albums && (
        <button className="album-strip" onClick={() => actions.modal({ kind: "immich" })}>
          <Cloud size={20} />
          <span>
            <b>Gym_Raw</b>
            <small>
              {sync.error || needsReview
                ? "Review transfers"
                : importing
                  ? importing + " importing"
                  : sync.scanned
                    ? videoCount(sync.found ?? 0) + " · checked " + dateTime(sync.scanned)
                    : sync.automatic
                      ? "Waiting for first sync"
                      : "Manual sync"}
            </small>
          </span>
          <span className="text-button">
            Browse videos <ArrowRight size={15} />
          </span>
        </button>
      )}
      <div className="workspace">
        <div className="picture-pane">
          {clip ? (
            <ClipPanel {...props} key={clip.id} clip={clip} />
          ) : (
            <VideoPicker importVideo={importVideo} immich={() => actions.modal({ kind: "immich" })} />
          )}
        </div>
        <div className="song-pane">
          {clip ? (
            <MatchesPanel {...props} />
          ) : (
            <Trending tracks={tracks} sources={state.sources} actions={actions} open={discover} />
          )}
        </div>
        <OutputPanel {...props} />
        <Queue {...props} />
      </div>
    </div>
  );
}
