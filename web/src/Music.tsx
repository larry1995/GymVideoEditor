import { StudioAudio } from "./Playback";
import { useEffect, useRef, useState, type FormEvent } from "react";
import {
  ArrowRight,
  Ban,
  Check,
  ChevronRight,
  Download,
  FileMusic,
  Heart,
  LibraryBig,
  ListPlus,
  Music2,
  Plus,
  Search,
  TrendingUp,
  Upload,
  X,
} from "lucide-react";
import { clock, dateTime, percent, problem, read } from "./api";
import { ClearState, Cover, External, SignalBars, TrackRow } from "./common";
import { LibrarySync } from "./LibrarySync";
import {
  genres,
  type Analysis,
  type Match,
  type MusicActions,
  type Song,
  type Source,
  type Track,
} from "./types";

const rankFor = (track: Track, source: string) => track.sources.find((c) => c.source === source)?.rank;
const sortChart = (tracks: Track[], source: string) =>
  tracks
    .filter((t) => !t.blocked && t.sources.some((c) => c.source === source))
    .sort((a, b) => (rankFor(a, source) ?? 1e5) - (rankFor(b, source) ?? 1e5));

export function Trending({
  tracks,
  sources,
  actions,
  open,
}: {
  tracks: Track[];
  sources: Source[];
  actions: MusicActions;
  open: (source: string) => void;
}) {
  const [source, setSource] = useState(() => localStorage.getItem("chart") ?? "shazam-viral");
  const ranked = new Set(
    tracks.flatMap((t) => t.sources.filter((s) => s.rank !== null).map((s) => s.source)),
  );
  const charts = sources.filter((s) => ranked.has(s.id) || s.id === source);
  const imports = [...ranked].filter((s) => s.startsWith("manual:"));
  const trending = sortChart(tracks, source).slice(0, 6);
  return (
    <section className="card trending">
      <div className="section-head">
        <h2>
          <TrendingUp className="lime" />
          Trending now
        </h2>
        <select
          className="small-select"
          value={source}
          aria-label="Chart"
          onChange={(e) => {
            localStorage.setItem("chart", e.target.value);
            setSource(e.target.value);
          }}
        >
          {charts.map((s) => (
            <option value={s.id} key={s.id}>
              {s.label}
            </option>
          ))}
          {imports.map((s) => (
            <option key={s} value={s}>
              {s.slice(7)} · imported
            </option>
          ))}
        </select>
      </div>
      {trending.length === 0 && (
        <ClearState title="No chart entries yet" text="Check refresh status or import a chart you use.">
          <button className="button" onClick={() => actions.modal({ kind: "sources" })}>
            View sources
          </button>
        </ClearState>
      )}
      <div className="chart-list">
        {trending.map((t) => (
          <TrackRow key={t.id} rank={rankFor(t, source)} track={t} compact actions={actions} />
        ))}
      </div>
      <button className="text-button all-music" onClick={() => open(source)}>
        Browse chart <ArrowRight size={16} />
      </button>
    </section>
  );
}

interface BrowseProps {
  tracks: Track[];
  actions: MusicActions;
  sources: Source[];
  initialSource: string;
  ace: boolean;
  library: boolean;
  refreshTracks: () => Promise<void>;
  openDownloads: () => void;
  openStudio: () => void;
}

export function Browse({
  tracks,
  actions,
  sources,
  initialSource,
  library,
  refreshTracks,
  ace,
  openDownloads,
  openStudio,
}: BrowseProps) {
  const [search, setSearch] = useState("");
  const [source, setSource] = useState(initialSource);
  const [genre, setGenre] = useState("");
  const [limit, setLimit] = useState(35);
  const [favorites, setFavorites] = useState(false);
  const full = !library && source === "downloads";
  const releases = tracks.filter((t) => !t.blocked && (t.download || t.origin));
  const available = releases.filter((t) => t.download).length;
  const inLibrary = releases.filter((t) => t.local).length;
  const losslessCount = releases.filter((t) => t.lossless).length;
  const pool = full ? releases : source && !library ? sortChart(tracks, source) : tracks;
  const filtered = pool
    .filter((t) => !t.blocked && (library ? !!t.local_name : full || t.sources.length > 0))
    .filter((t) => !favorites || (t.artist && actions.prefs.artists.includes(t.artist)))
    .filter((t) => !genre || t.styles.includes(genre))
    .filter((t) =>
      [
        t.title,
        t.artist,
        t.album,
        t.library_format,
        !library && t.lossless ? "lossless " + t.lossless.format : null,
        t.local_name,
        ...t.genres,
        ...t.styles,
        t.category,
        t.language,
        ...t.sources.map((c) => c.platform),
      ]
        .join(" ")
        .toLowerCase()
        .includes(search.trim().toLowerCase()),
    );
  if (full) filtered.sort((a, b) => Number(!!b.download) - Number(!!a.download));
  if (!source && !library)
    filtered.sort((a, b) => (b.popularity_score ?? -1) - (a.popularity_score ?? -1));
  const imports = Array.from(
    new Set(
      tracks.flatMap((t) => t.sources.map((c) => c.source)).filter((s) => s.startsWith("manual:")),
    ),
  );
  return (
    <div className="page">
      <div className="heading">
        <div>
          <h1>{library ? "Local library" : "Discover music"}</h1>
          <p>
            {library
              ? "Your recordings, analyzed on this computer."
              : full
                ? `${available} ready to download · ${inLibrary} in Library · ${losslessCount} with lossless audio. Open a song for formats and usage terms.`
                : "Browse charts or choose Full tracks to find downloadable releases."}
          </p>
        </div>
        <div className="actions">
          <button
            className={"button" + (full ? " picked" : "")}
            aria-pressed={full}
            onClick={() => (library ? openDownloads() : setSource(full ? "" : "downloads"))}
          >
            <Download /> Full tracks · {releases.length}
          </button>
          {library && ace && (
            <button className="button" onClick={() => actions.modal({ kind: "ace" })}>
              ACE-Step
            </button>
          )}
          {!library && (
            <button className="button" onClick={() => actions.modal({ kind: "sources" })}>
              Data sources
            </button>
          )}
          <button
            className="button primary"
            onClick={() => (library ? actions.importAudio(null) : actions.modal({ kind: "metadata" }))}
          >
            {library ? (
              <>
                <Upload />
                Import audio
              </>
            ) : (
              <>
                <ListPlus />
                Add song or CSV
              </>
            )}
          </button>
        </div>
      </div>
      {library && <LibrarySync refreshTracks={refreshTracks} />}
      <div className="filters">
        <label className="search">
          <Search size={18} />
          <input
            aria-label="Search music"
            type="search"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder={library ? "Song, artist, album or format" : "Song, artist, genre or language"}
          />
        </label>
        {!library && (
          <select aria-label="Source filter" value={source} onChange={(e) => setSource(e.target.value)}>
            <option value="">All sources</option>
            <option value="downloads">Full tracks</option>
            {sources
              .filter((s) => s.enabled || s.count)
              .map((s) => (
                <option key={s.id} value={s.id}>
                  {s.label}
                </option>
              ))}
            {imports.map((s) => (
              <option key={s} value={s}>
                {s.slice(7)} · imported
              </option>
            ))}
          </select>
        )}
        <select aria-label="Genre filter" value={genre} onChange={(e) => setGenre(e.target.value)}>
          <option value="">All genres</option>
          {genres.map((g) => (
            <option key={g}>{g}</option>
          ))}
        </select>
        <button
          className={"button" + (favorites ? " picked" : "")}
          aria-pressed={favorites}
          onClick={() => setFavorites(!favorites)}
        >
          <Heart />
          Favorite artists
        </button>
      </div>
      <section className="card browse">
        <div className="section-head">
          <h3>
            {filtered.length.toLocaleString()} {filtered.length === 1 ? "track" : "tracks"}
          </h3>
          <button className="text-button" onClick={() => actions.modal({ kind: "preferences" })}>
            Preferences <ChevronRight size={15} />
          </button>
        </div>
        {filtered.slice(0, limit).map((t) => (
          <TrackRow
            key={t.id}
            track={t}
            rank={
              library || full
                ? undefined
                : source
                  ? (rankFor(t, source) ?? null)
                  : (t.sources[0]?.rank ?? null)
            }
            actions={actions}
          />
        ))}
        {filtered.length === 0 && (
          <ClearState
            title={
              full && !releases.length
                ? "Check for releases"
                : library && !tracks.some((t) => t.local)
                  ? "Bring your music"
                  : "No matching tracks"
            }
            text={
              full && !releases.length
                ? "Open Data sources and refresh enabled sources to check the publishers’ pages."
                : library
                  ? "Import MP3, WAV, FLAC, M4A or AAC. You can select several files."
                  : "Try another search or source, or add a song you found."
            }
          >
            {full && !releases.length ? (
              <button className="button" onClick={() => actions.modal({ kind: "sources" })}>
                Data sources
              </button>
            ) : (
              <button
                className="button"
                onClick={() =>
                  library ? actions.importAudio(null) : actions.modal({ kind: "metadata" })
                }
              >
                {library ? (
                  <>
                    <FileMusic />
                    Import audio
                  </>
                ) : (
                  <>
                    <Plus />
                    Add metadata
                  </>
                )}
              </button>
            )}
          </ClearState>
        )}
        {limit < filtered.length && (
          <button className="button load" onClick={() => setLimit(limit + 35)}>
            Show more
          </button>
        )}
      </section>
      {actions.selected.length > 0 && (
        <button className="button primary return" onClick={openStudio}>
          Back to studio · {actions.selected.length} selected
          <ArrowRight />
        </button>
      )}
    </div>
  );
}

function AudioDetails({ track }: { track: Track }) {
  const [analysis, setAnalysis] = useState<Analysis>();
  const [error, setError] = useState("");
  const [position, setPosition] = useState(0);
  const audio = useRef<HTMLAudioElement>(null);
  useEffect(() => {
    read<Analysis>("/tracks/" + track.id + "/analysis")
      .then(setAnalysis)
      .catch((err) => setError(problem(err)));
  }, [track.id]);
  const seek = (seconds: number) => {
    if (audio.current) {
      audio.current.currentTime = seconds;
      audio.current.play().catch((err) => setError(problem(err)));
    }
  };
  return (
    <div className="detail-block">
      <h3>Audio analysis</h3>
      <p>{track.analysis_summary} · Estimated from this file</p>
      {analysis && (
        <>
          <SignalBars
            values={analysis.energy_curve}
            position={position}
            focus={null}
            marks={analysis.drops.map((v) => v / analysis.duration)}
            onSeek={(v) => seek(v * analysis.duration)}
            label="Energy and drop markers"
          />
          <StudioAudio
            ref={audio}
            controls
            preload="metadata"
            src={"/api/tracks/" + track.id + "/audio"}
            onTimeUpdate={(e) => setPosition(e.currentTarget.currentTime / analysis.duration)}
          />
          <div className="stamp-list">
            {analysis.drops.map((t) => (
              <button key={"d" + t} onClick={() => seek(t)}>
                Drop {clock(t)}
              </button>
            ))}
            {analysis.choruses.map((t) => (
              <button key={"c" + t} onClick={() => seek(t)}>
                Hook {clock(t)}
              </button>
            ))}
          </div>
          <details>
            <summary>Beats, onsets and suggested segments</summary>
            <p>Downbeats assume four beats per bar. Repeated phrases are possible hooks.</p>
            <div className="stamp-list">
              {analysis.segments.map((s) => (
                <button key={s.length} onClick={() => seek(s.start)}>
                  {s.length}s from {clock(s.start)}
                </button>
              ))}
            </div>
            {(["downbeats", "beats", "onsets"] as const).map((key) => (
              <div key={key} className="stamp-scroll">
                <b>
                  {key} · {analysis[key].length}
                </b>
                <p>{analysis[key].map((t) => t.toFixed(2)).join(", ") || "None detected"}</p>
              </div>
            ))}
          </details>
        </>
      )}
      {error && <p className="error">{error}</p>}
    </div>
  );
}

export function TrackDetails({
  track,
  actions,
  match,
  sources,
  retag,
}: {
  track: Track;
  actions: MusicActions;
  match: Match | undefined;
  sources: Source[];
  retag: (tags: Song) => void;
}) {
  const favorite = !!track.artist && actions.prefs.artists.includes(track.artist);
  const selected = actions.selected.includes(track.id);
  const release = track.download ?? track.origin;
  const originalFormat = track.local_name?.split(".").pop()?.toUpperCase();
  const edition = track.lossless;
  function correct(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    retag({
      title: String(data.get("title")),
      artist: String(data.get("artist")) || null,
      genres: String(data.get("genre"))
        .split("|")
        .map((g) => g.trim())
        .filter(Boolean),
      language: String(data.get("language")) || null,
      release_date: String(data.get("release")) || null,
      bpm: null,
      duration: null,
      energy: null,
      artwork: null,
      cue: data.get("cue") ? Number(data.get("cue")) : null,
    });
  }
  return (
    <div className="stack">
      <div className="track-id">
        <Cover track={track} />
        <div>
          <h2>{track.title}</h2>
          <p>
            {track.artist || "Artist unavailable"}
            {track.album && " · " + track.album}
          </p>
          <span className={"pill " + (track.local ? "local" : "")}>
            {track.local
              ? "Local file" + (track.library_format ? " · " + track.library_format : "")
              : track.download || edition
                ? "Full track available"
                : "Metadata only"}
          </span>
        </div>
      </div>
      <div className="actions">
        {!track.blocked && (
          <button className="button primary" onClick={() => actions.toggle(track)}>
            {selected ? (
              <>
                <X />
                Remove from edit
              </>
            ) : (
              <>
                <Plus />
                Add to edit
              </>
            )}
          </button>
        )}
        <button className="button" onClick={() => actions.block(track)}>
          <Ban />
          {track.blocked ? "Unblock" : "Block song"}
        </button>
        {track.artist && (
          <button className="button" onClick={() => actions.favorite(track.artist!)}>
            <Heart fill={favorite ? "currentColor" : "none"} />
            {favorite ? "Unfavorite artist" : "Favorite artist"}
          </button>
        )}
      </div>
      {track.local && (
        <AudioDetails key={[track.id, track.local_name, track.library_format].join("/")} track={track} />
      )}
      {track.local && !track.origin && (
        <a className="button" href={"/api/tracks/" + track.id + "/original"} download>
          <Download /> Save original {originalFormat}
        </a>
      )}
      {release && (
        <div className="release-info">
          <h3>{track.origin ? "Download source & credit" : "Artist release"}</h3>
          {track.origin && !track.local && !track.needs_scan && (
            <p className="error">
              The recording is missing or changed. Download it again to verify the original.
            </p>
          )}
          <p>{release.notice}</p>
          <div className="actions">
            <External href={release.url}>Release page</External>
            <External href={release.terms}>Usage terms</External>
          </div>
          <div className="actions">
            {(track.local || track.needs_scan) && track.origin && (
              <a className="button" href={"/api/tracks/" + track.id + "/original"} download>
                <Download /> Save original {originalFormat}
              </a>
            )}
            {track.download && !track.blocked && (
              <button className="button primary" onClick={() => actions.download(track)}>
                <Download /> Download MP3
              </button>
            )}
            {edition && !edition.local && !track.blocked && !track.needs_scan && (
              <button className="button" onClick={() => actions.downloadLossless(track)}>
                <Download /> Download {edition.format} · {(edition.size_bytes / 1048576).toFixed(1)} MiB
              </button>
            )}
            {edition?.local && originalFormat !== edition.format && !track.blocked && (
              <a className="button" href={"/api/tracks/" + track.id + "/lossless"} download>
                <Download /> Save original {edition.format}
              </a>
            )}
          </div>
          <details>
            <summary>Music credit</summary>
            <p className="music-credit">{release.credit}</p>
          </details>
        </div>
      )}
      {match && (
        <div className="detail-block">
          <h3>Match score · {match.score}/100</h3>
          {match.factors.map((f) => (
            <div className="factor" key={f.reason}>
              <span>{f.reason}</span>
              <b>
                {f.points >= 0 ? "+" : ""}
                {f.points}
              </b>
            </div>
          ))}
          <small>Scores are capped at 100. Unknown audio features don’t earn measurement points.</small>
        </div>
      )}
      <dl className="metadata">
        {[
          ["Genre", track.genres.join(" · ")],
          [track.local ? "Tempo estimate" : "Tempo", track.bpm ? track.bpm + " BPM" : null],
          [
            track.local ? "Energy estimate" : "Energy",
            track.energy !== null ? percent(track.energy) : null,
          ],
          ["Duration", track.duration ? clock(track.duration) : null],
          ["Release", track.release_date],
          ["Language", track.language],
          ["Used", track.uses + " edits"],
          ["Updated", dateTime(track.updated)],
          [
            "Popularity",
            track.popularity_score !== null
              ? Math.round(track.popularity_score) + "/100 · rank signal"
              : null,
          ],
          ["Category", track.category],
        ].map(([key, value]) => (
          <div key={key}>
            <dt>{key}</dt>
            <dd>{value || "Unknown"}</dd>
          </div>
        ))}
      </dl>
      {track.needs_scan && (
        <p className="error">
          The original is safe. The organized copy changed or is missing. Move any edited copy out of
          Music/Library and choose Scan now to rebuild it.
        </p>
      )}
      {!track.local && !track.needs_scan && (
        <div className="info">
          <p>
            {track.local_name && !track.origin && "The indexed audio file is missing. "}Use a social
            export and add the song in the platform’s own editor
            {track.origin ? "." : ", or link your permitted recording."}
          </p>
          {!track.origin && (
            <button className="button" onClick={() => actions.importAudio(track.id)}>
              <Upload />
              Link local audio
            </button>
          )}
        </div>
      )}
      {track.local_name && (
        <details>
          <summary>Edit file tags</summary>
          <p>{track.local_name}</p>
          <form className="form-grid" onSubmit={correct}>
            <label>
              Song title
              <input name="title" required defaultValue={track.title} />
            </label>
            <label>
              Artist
              <input name="artist" defaultValue={track.artist ?? ""} />
            </label>
            <label>
              Genres (use | to separate)
              <input name="genre" defaultValue={track.genres.join(" | ")} />
            </label>
            <label>
              Language
              <input name="language" defaultValue={track.language ?? ""} />
            </label>
            <label>
              Release date
              <input name="release" defaultValue={track.release_date ?? ""} />
            </label>
            <label>
              Song cue (seconds)
              <input name="cue" type="number" min="0" step="0.01" defaultValue={track.cue ?? ""} />
            </label>
            <button className="button">
              <Check />
              Save tags
            </button>
          </form>
        </details>
      )}
      {track.sources.length > 0 && (
        <div className="detail-block">
          <h3>
            <LibraryBig size={18} /> Sources
          </h3>
          {track.sources.map((c) => {
            const name =
              (sources.find((s) => s.id === c.source)?.label ?? c.platform + " · imported") +
              (c.rank ? " #" + c.rank : "");
            return (
              <div className="credit" key={c.source}>
                {c.url ? <External href={c.url}>{name}</External> : <b>{name}</b>}
                <small>{c.as_of || dateTime(c.updated)}</small>
              </div>
            );
          })}
          <p>
            Listings show where a song was found. Check availability in the destination app. The rank
            signal is calculated locally from the strongest listing.
          </p>
        </div>
      )}
    </div>
  );
}

export function AddMetadata({
  save,
  csv,
}: {
  save: (value: unknown) => void;
  csv: (file: File, source: string) => void;
}) {
  const [source, setSource] = useState("TikTok");
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const optional = (field: string) => (data.get(field) ? Number(data.get(field)) : null);
    save({
      song: {
        title: data.get("title"),
        artist: data.get("artist"),
        genres: data.get("genre") ? [data.get("genre")] : [],
        bpm: optional("bpm"),
        energy: optional("energy"),
        language: data.get("language") || null,
        cue: optional("cue"),
      },
      listing: { platform: source, url: data.get("url") || null, rank: optional("rank") },
    });
  }
  return (
    <div className="stack">
      <p>Add a sound you found in-app. No audio will be downloaded.</p>
      <label>
        Source
        <select value={source} onChange={(e) => setSource(e.target.value)}>
          {[
            "TikTok",
            "Instagram Reels",
            "YouTube Shorts",
            "Spotify Charts",
            "Billboard Hot 100",
            "Workout playlist",
            "Other",
          ].map((p) => (
            <option key={p}>{p}</option>
          ))}
        </select>
      </label>
      <details>
        <summary>Import a CSV from {source}</summary>
        <p>
          UTF-8 CSV with title and artist columns, or a Spotify Charts export. Optional columns include
          rank, genre, language, release_date, bpm, energy (0–1), cue (seconds), platform and url.
        </p>
        <input
          type="file"
          aria-label="Chart CSV"
          accept=".csv"
          onChange={(e) => {
            const file = e.target.files?.[0];
            if (file) csv(file, source);
          }}
        />
      </details>
      <form className="form-grid" onSubmit={submit}>
        <label>
          Song title
          <input required name="title" />
        </label>
        <label>
          Artist
          <input required name="artist" />
        </label>
        <label className="wide">
          Source URL
          <input type="url" name="url" placeholder="https://" />
        </label>
        <label>
          Genre
          <input name="genre" list="genres" />
        </label>
        <datalist id="genres">
          {genres.map((g) => (
            <option key={g}>{g}</option>
          ))}
        </datalist>
        <label>
          Language
          <input name="language" />
        </label>
        <label>
          Rank
          <input name="rank" type="number" min="1" />
        </label>
        <label>
          BPM
          <input name="bpm" type="number" step="0.1" min="1" max="400" />
        </label>
        <label>
          Energy (0–1)
          <input type="number" step="0.01" min="0" max="1" name="energy" />
        </label>
        <label>
          Song accent (seconds)
          <input type="number" step="0.01" min="0" name="cue" />
        </label>
        <button type="submit" className="button primary wide">
          <Music2 />
          Add song
        </button>
      </form>
    </div>
  );
}
