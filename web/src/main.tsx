import "@fontsource-variable/dm-sans";
import "@fontsource-variable/space-grotesk";
import "./style.css";
import "./responsive.css";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import {
  AudioLines,
  CircleAlert,
  CircleCheck,
  Clapperboard,
  Compass,
  Download,
  HardDrive,
  Library,
  LoaderCircle,
  RefreshCw,
  SlidersHorizontal,
  X,
} from "lucide-react";
import {
  canRetry,
  downloadFile,
  flip,
  monitor,
  percent,
  problem,
  read,
  send,
  stopped,
  stopReason,
  upload,
} from "./api";
import { Dialog } from "./common";
import { Exports } from "./Exports";
import { AddMetadata, Browse, TrackDetails } from "./Music";
import { Soundtrack } from "./Soundtrack";
import { AcePanel, ImmichPanel, PreferencesPanel, SourcesPanel } from "./Settings";
import { initialOutput, Studio, type Output } from "./Studio";
import {
  initialSettings,
  type Clip,
  type Dashboard,
  type Edit,
  type Job,
  type JobKind,
  type Matches,
  type Modal,
  type Mode,
  type MusicActions,
  type Page,
  type Pool,
  type Preferences,
  type Settings,
  type Song,
  type Stage,
  type Track,
  type TransferSummary,
} from "./types";

const navigation = {
  Studio: Clapperboard,
  Music: AudioLines,
  Discover: Compass,
  Library,
  Exports: Download,
};
const pages = Object.keys(navigation) as Page[];
const titles = {
  track: "Track details",
  metadata: "Add music",
  preferences: "Preferences",
  sources: "Discovery sources",
  immich: "Immich",
  ace: "ACE-Step",
};
const currentPage = (): Page =>
  pages.find((name) => name.toLowerCase() === location.hash.slice(1)) ?? "Studio";
type Notice = { message: string; error: boolean; retry?: () => void };

function CancelJob({ id }: { id: string }) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  async function cancel() {
    setPending(true);
    setError("");
    try {
      await send<Job>("/jobs/" + id + "/cancel", "POST", null);
    } catch (err) {
      setError(problem(err));
      setPending(false);
    }
  }
  return (
    <>
      <button className="button" disabled={pending} onClick={() => void cancel()}>
        {pending ? "Cancelling…" : "Cancel job"}
      </button>
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
    </>
  );
}

function App() {
  const [page, setPage] = useState<Page>(currentPage);
  const [state, setState] = useState<Dashboard>();
  const [tracks, setTracks] = useState<Track[]>([]);
  const [modal, setModal] = useState<Modal | null>(null);
  const [clipId, setClipId] = useState<string | null>(() => localStorage.getItem("clip"));
  const [settings, setSettings] = useState<Settings>(initialSettings);
  const [output, setOutput] = useState<Output>(initialOutput);
  const [filters, setFilters] = useState<Record<Mode, Pool>>({ social: "all", local: "local" });
  const pool = filters[output.mode];
  const [exclude, setExclude] = useState<string[]>([]);
  const [matches, setMatches] = useState<Matches>();
  const [matchError, setMatchError] = useState("");
  const [source, setSource] = useState("");
  const [selected, setSelected] = useState<string[]>([]);
  const [cues, setCues] = useState<Record<string, number | null>>({});
  const [editId, setEditId] = useState<string | null>(null);
  const [stage, setStage] = useState<Stage | Job | null>(null);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const linkId = useRef<string | null>(null);
  const catalogRequest = useRef(0);
  const active = state?.clips.find((c) => c.id === clipId);
  const selection = selected
    .map((id) => tracks.find((track) => track.id === id))
    .filter((t): t is Track => !!t && !t.blocked);

  function message(value: string) {
    setNotice({ message: value, error: false });
  }
  function fail(error: unknown) {
    setNotice({ message: problem(error), error: true });
  }
  function navigate(next: Page) {
    location.hash = next.toLowerCase();
    setPage(next);
    setModal(null);
    window.scrollTo({ top: 0, behavior: "instant" });
  }
  const refreshTracks = useCallback(async () => {
    const request = ++catalogRequest.current;
    const catalog = await read<Track[]>("/tracks");
    if (request !== catalogRequest.current) return;
    setTracks((old) => (JSON.stringify(old) === JSON.stringify(catalog) ? old : catalog));
    setSelected((old) => old.filter((id) => catalog.some((t) => t.id === id && !t.blocked)));
  }, []);
  const receiveClips = useCallback((clips: Clip[]) => {
    setState((previous) => (previous ? { ...previous, clips } : previous));
  }, []);
  async function refresh() {
    const [next] = await Promise.all([read<Dashboard>("/studio"), refreshTracks()]);
    setState(next);
  }
  async function load() {
    try {
      await refresh();
      const pending = sessionStorage.getItem("videoeditor-job");
      if (pending) {
        const { id, kind } = JSON.parse(pending) as { id: string; kind: JobKind };
        await follow(id, kind);
      }
    } catch (error) {
      fail(error);
    }
  }
  useEffect(() => {
    void load();
    const back = () => {
      setPage(currentPage());
      setModal(null);
    };
    window.addEventListener("hashchange", back);
    return () => window.removeEventListener("hashchange", back);
  }, []);
  useEffect(() => {
    document.title = "VideoEditor · " + page;
  }, [page]);
  useEffect(() => {
    if (!notice || notice.error) return;
    const timeout = window.setTimeout(() => setNotice(null), 3800);
    return () => window.clearTimeout(timeout);
  }, [notice]);
  useEffect(() => {
    if (!state || !state.daily) return;
    const timer = window.setInterval(() => void refresh().catch(fail), state.refreshing ? 2400 : 300000);
    return () => window.clearInterval(timer);
  }, [state?.daily, state?.refreshing]);
  useEffect(() => {
    if (!state?.immich.configured) return;
    let active = true;
    const current = state.transfers;
    const busy = current.items.some((t) => t.job.status === "queued" || t.job.status === "running");
    async function pollTransfers() {
      const transfers = await read<TransferSummary>("/immich/transfers");
      if (!active) return;
      const newClip = transfers.items.some(
        (t) =>
          t.direction === "import" &&
          t.job.status === "done" &&
          !state?.clips.some((c) => c.id === t.job.results[0]),
      );
      if (newClip) {
        const studio = await read<Dashboard>("/studio");
        if (active) setState(studio);
      } else if (JSON.stringify(current) !== JSON.stringify(transfers)) {
        setState((previous) => (previous ? { ...previous, transfers } : previous));
      }
    }
    const timer = window.setInterval(() => void pollTransfers().catch(fail), busy ? 1400 : 9000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [state]);
  useEffect(() => {
    if (!active) {
      setMatches(undefined);
      return;
    }
    if (page !== "Studio") return;
    let stale = false;
    setMatchError("");
    setMatches(undefined);
    const timer = window.setTimeout(() => {
      send<Matches>("/clips/" + active.id + "/matches", "POST", { settings, pool, exclude })
        .then((value) => {
          if (!stale) setMatches(value);
        })
        .catch((err) => {
          if (!stale) setMatchError(problem(err));
        });
    }, 140);
    return () => {
      stale = true;
      window.clearTimeout(timer);
    };
  }, [active?.id, settings, pool, exclude, tracks, page]);

  function remember(id: string | null) {
    setClipId(id);
    if (id) localStorage.setItem("clip", id);
    else localStorage.removeItem("clip");
  }
  function chooseClip(id: string | null) {
    remember(id);
    setSettings(initialSettings);
    setExclude([]);
    setCues({});
    setOutput((previous) => ({ ...previous, permission: false }));
  }
  async function follow(id: string, kind: JobKind) {
    sessionStorage.setItem("videoeditor-job", JSON.stringify({ id, kind }));
    try {
      const job = await monitor(id, setStage);
      if (stopped(job)) {
        setNotice({
          message: stopReason(job),
          error: true,
          retry: canRetry(job) ? () => retryJob(id, kind) : undefined,
        });
        // Release the pending marker before a retry can start, even on a restored tab.
        if (job.kind === "import" || job.kind === "return") void refresh().catch(fail);
        return;
      }
      const results = job.results;
      await refresh();
      if (kind === "clip") {
        chooseClip(results[0]);
        if (currentPage() !== "Music") navigate("Studio");
      } else if (kind === "soundtrack") {
        setEditId(results[0]);
        downloadFile("/api/exports/" + results[0] + "/download");
        message("配乐视频已生成，可在 Exports 重新下载。");
      } else if (kind === "export") {
        setEditId(results[0]);
        navigate("Exports");
      } else if (kind === "return") {
        message("Saved in Immich · Gym_Edited");
      } else if (kind === "download") {
        setOutput((previous) => ({ ...previous, permission: false }));
        setModal({ kind: "track", id: results[0] });
        message("Full track verified and added to Library");
      } else {
        if (currentPage() !== "Music") navigate("Library");
        message("Generated audio added to your local library");
      }
    } finally {
      sessionStorage.removeItem("videoeditor-job");
      setStage(null);
    }
  }
  async function runJob(task: Promise<Job>, kind: JobKind) {
    setNotice(null);
    setModal(null);
    setStage({ progress: 0, message: kind === "clip" ? "Importing video" : "Preparing job" });
    try {
      await follow((await task).id, kind);
    } catch (error) {
      setStage(null);
      fail(error);
    }
  }
  function retryJob(id: string, kind: JobKind) {
    void runJob(send<Job>("/jobs/" + id + "/retry", "POST", null), kind);
  }
  function replace(edit: Edit) {
    remember(edit.clip_id);
    setSettings(edit.settings);
    setSelected([]);
    setCues({});
    setOutput({
      mode: edit.mode,
      platform: edit.platform,
      aspect: edit.aspect,
      permission: false,
      duck: edit.mode === "local" ? edit.duck : true,
      music_volume: edit.music_volume || 0.65,
    });
    setFilters({ social: "all", local: "local" });
    setExclude(edit.track_id ? [edit.track_id] : []);
    navigate("Studio");
  }
  function build() {
    if (!active) return;
    const choices =
      selection.length > 0
        ? selection.map((t) => ({ track_id: t.id, cue: cues[t.id] }))
        : [{ track_id: null }];
    void runJob(
      send<Job>("/clips/" + active.id + "/exports", "POST", { settings, ...output, choices }),
      "export",
    );
  }
  function rotate() {
    const more = matches?.matches.map((m) => m.track.id) ?? [];
    setExclude(more.length ? [...new Set([...exclude, ...more])] : []);
  }
  function setFilter(next: Pool) {
    setExclude([]);
    setFilters((current) => ({ ...current, [output.mode]: next }));
  }
  function changeOutput(next: Output) {
    if (output.mode === next.mode) {
      setOutput(next);
      return;
    }
    setExclude([]);
    setFilters((current) => ({ ...current, local: "local" }));
    setOutput({ ...next, permission: false });
  }
  function importAudio(link: string | null) {
    linkId.current = link;
    if (input.current) {
      input.current.multiple = !link;
      input.current.click();
    }
  }
  async function importFiles(files: File[]) {
    if (files.length === 0) return;
    const link = linkId.current;
    setModal(null);
    setNotice(null);
    const errors: string[] = [];
    let duplicates = 0;
    let lastId = "";
    for (const [i, file] of files.entries()) {
      setStage({
        progress: i / files.length,
        message: "Analyzing " + file.name + " (" + (i + 1) + "/" + files.length + ")",
      });
      try {
        const added = await upload<{ id: string; duplicate: boolean }>(
          "/audio" + (link ? "?link=" + link : ""),
          file,
        );
        lastId = added.id;
        if (added.duplicate) duplicates++;
      } catch (error) {
        errors.push(file.name + " · " + problem(error));
      }
    }
    setStage(null);
    await refresh();
    const summary =
      files.length - duplicates - errors.length + " imported · " + duplicates + " duplicates";
    if (errors.length) fail(new Error(summary + " · " + errors.join(" · ")));
    else if (link && lastId !== link)
      message("Already in your library under different tags. Edit file tags to link it.");
    else message(summary);
    if (files.length === 1 && lastId) setModal({ kind: "track", id: lastId });
  }
  async function savePrefs(next: Preferences) {
    await send<Preferences>("/preferences", "PUT", next);
    await refresh();
  }
  async function metadata(pending: Promise<string[]>) {
    const ids = await pending;
    await refresh();
    setModal(ids.length === 1 ? { kind: "track", id: ids[0] } : null);
    message(ids.length + " songs indexed");
  }
  async function refreshFeeds() {
    setRefreshing(true);
    try {
      const errors = await send<string[]>("/sources/refresh", "POST", null);
      await refresh();
      if (errors.length)
        fail(new Error("Some charts could not refresh. See Discovery sources for details."));
      else message("Music charts refreshed");
    } finally {
      setRefreshing(false);
    }
  }
  function toggle(track: Track) {
    if (!selected.includes(track.id) && selected.length >= 5) {
      fail(new Error("Choose up to five tracks. Remove a selection to add another."));
      return;
    }
    setSelected(flip(selected, track.id));
    setModal(null);
    setOutput((prev) => ({ ...prev, permission: false }));
    if (!selected.includes(track.id)) message("Added " + track.title + " to this edit");
  }
  const noticeView = notice && (
    <div
      className={"notice" + (notice.error ? " failure" : "")}
      role={notice.error ? "alert" : "status"}
    >
      {notice.error ? <CircleAlert /> : <CircleCheck />}
      <span>{notice.message}</span>
      {notice.retry && (
        <button className="text-button" onClick={notice.retry}>
          Retry
        </button>
      )}
      <button className="icon" aria-label="Dismiss" onClick={() => setNotice(null)}>
        <X />
      </button>
    </div>
  );
  if (!state)
    return (
      <div className="loading">
        {noticeView}
        <img src="/brand.svg" alt="" />
        VideoEditor
        {notice ? (
          <button
            className="button"
            onClick={() => {
              setNotice(null);
              void load();
            }}
          >
            Retry
          </button>
        ) : (
          <LoaderCircle className="spin" />
        )}
      </div>
    );

  const prefs = state.preferences;
  const actions: MusicActions = {
    prefs,
    selected,
    modal: setModal,
    toggle,
    importAudio,
    download: (track) =>
      void runJob(send<Job>("/tracks/" + track.id + "/download", "POST", null), "download"),
    downloadLossless: (track) =>
      void runJob(send<Job>("/tracks/" + track.id + "/lossless", "POST", null), "download"),
    inspect: (track) => setModal({ kind: "track", id: track.id }),
    favorite: (artist) =>
      void savePrefs({ ...prefs, artists: flip(prefs.artists, artist) })
        .then(() => message(prefs.artists.includes(artist) ? "Artist removed" : "Artist saved"))
        .catch(fail),
    block: (track) =>
      void savePrefs({ ...prefs, blocked: flip(prefs.blocked, track.id) })
        .then(() => {
          setModal(null);
          message(track.blocked ? "Song restored" : "Song blocked");
        })
        .catch(fail),
  };
  function modalContent(current: Modal): ReactNode {
    if (!state) return null;
    switch (current.kind) {
      case "preferences":
        return (
          <PreferencesPanel
            state={state}
            tracks={tracks}
            immich={() => setModal({ kind: "immich" })}
            save={(value) =>
              void savePrefs(value)
                .then(() => {
                  setModal(null);
                  message("Preferences saved");
                })
                .catch(fail)
            }
          />
        );
      case "sources":
        return (
          <SourcesPanel
            state={{ ...state, refreshing: state.refreshing || refreshing }}
            refresh={() => void refreshFeeds().catch(fail)}
          />
        );
      case "immich":
        return (
          <ImmichPanel
            state={state}
            refresh={refresh}
            choose={(id, albumId) => {
              const query = albumId ? "raw&album_id=" + encodeURIComponent(albumId) : "all";
              void runJob(send<Job>("/immich/videos/" + id + "?scope=" + query, "POST", null), "clip");
            }}
            retry={(item) => retryJob(item.job.id, item.direction === "import" ? "clip" : "return")}
          />
        );
      case "ace":
        return (
          <AcePanel
            generate={(prompt, duration) =>
              void runJob(send<Job>("/ace", "POST", { prompt, duration }), "ace")
            }
          />
        );
      case "metadata":
        return (
          <AddMetadata
            save={(data) => void metadata(send<string[]>("/metadata", "POST", data)).catch(fail)}
            csv={(file, platform) =>
              void metadata(
                upload<string[]>("/metadata/csv?source=" + encodeURIComponent(platform), file),
              ).catch(fail)
            }
          />
        );
      case "track": {
        const track = tracks.find((t) => t.id === current.id);
        const retag = async (song: Song) => {
          const id = await send<string>("/tracks/" + current.id, "PUT", song);
          await refresh();
          setModal({ kind: "track", id });
          message("File tags updated");
        };
        return track ? (
          <TrackDetails
            track={track}
            actions={actions}
            retag={(tags) => void retag(tags).catch(fail)}
            match={
              page === "Music" ? current.match : matches?.matches.find((m) => m.track.id === current.id)
            }
            sources={state.sources}
          />
        ) : (
          <p>This listing is no longer available.</p>
        );
      }
    }
  }
  const updating = state.refreshing || refreshing;
  const hasFailed = state.sources.some((s) => s.error);
  return (
    <>
      <header className="top">
        <div className="wrap top-inner">
          <button className="brand" onClick={() => navigate("Studio")}>
            <img src="/brand.svg" alt="" />
            VideoEditor
          </button>
          <nav aria-label="Main navigation">
            {pages.map((name) => {
              const Icon = navigation[name];
              return (
                <button
                  key={name}
                  onClick={() => {
                    if (name === "Discover") setSource("");
                    navigate(name);
                  }}
                  aria-current={page === name ? "page" : undefined}
                >
                  <Icon />
                  {name === "Music" ? "选配乐" : name}
                </button>
              );
            })}
          </nav>
          <div className="header-tools">
            <button
              className={"status" + (hasFailed ? " issue" : "")}
              onClick={() => setModal({ kind: "sources" })}
              aria-label="Chart status and sources"
            >
              {updating ? <RefreshCw className="spin" size={13} /> : <i />}
              <span>
                {updating
                  ? "Refreshing"
                  : hasFailed
                    ? "Check charts"
                    : tracks.length.toLocaleString() + " tracks"}
              </span>
            </button>
            <button
              className="icon"
              aria-label="Preferences"
              title="Preferences"
              onClick={() => setModal({ kind: "preferences" })}
            >
              <SlidersHorizontal />
            </button>
          </div>
        </div>
      </header>
      <main className="wrap">
        {page === "Music" && (
          <Soundtrack
            clip={active ?? state.clips[0]}
            suspended={!!modal || !!stage}
            state={state}
            tracks={tracks}
            actions={actions}
            refreshTracks={refreshTracks}
            choose={chooseClip}
            importVideo={(file) => void runJob(upload<Job>("/clips", file), "clip")}
            exportTrack={(clip, track, volume, permission, platform) => {
              const mode: Mode = track.local ? "local" : "social";
              const request = {
                ...initialOutput,
                settings: initialSettings,
                mode,
                platform,
                music_volume: volume,
                permission,
                choices: [{ track_id: track.id, cue: null }],
              };
              void runJob(
                send<Job>("/clips/" + clip.id + "/exports", "POST", request),
                track.local ? "soundtrack" : "export",
              );
            }}
          />
        )}
        {page === "Studio" && (
          <Studio
            {...{
              state,
              tracks,
              actions,
              settings,
              output,
              matches,
              pool,
              rotate,
              cues,
              setCues,
              matchError,
              receiveClips,
            }}
            choose={(clip: Clip | undefined) => chooseClip(clip?.id ?? null)}
            clip={active}
            selected={selection}
            setOutput={changeOutput}
            setPool={setFilter}
            configure={setSettings}
            importVideo={(file) => void runJob(upload<Job>("/clips", file), "clip")}
            retryImport={stage ? null : (id) => retryJob(id, "clip")}
            discover={(s) => {
              setSource(s);
              navigate("Discover");
            }}
            render={build}
          />
        )}
        {(page === "Library" || page === "Discover") && (
          <Browse
            key={page + source}
            tracks={tracks}
            sources={state.sources}
            actions={actions}
            library={page === "Library"}
            refreshTracks={refreshTracks}
            ace={state.ace}
            initialSource={page === "Library" ? "" : source}
            openDownloads={() => {
              setSource("downloads");
              navigate("Discover");
            }}
            openStudio={() => navigate("Studio")}
          />
        )}
        {page === "Exports" && (
          <Exports
            state={state}
            active={editId}
            select={setEditId}
            replace={replace}
            deliver={(id, retryId) =>
              retryId
                ? retryJob(retryId, "return")
                : void runJob(send<Job>("/exports/" + id + "/immich", "POST", null), "return")
            }
            connect={() => setModal({ kind: "immich" })}
            studio={() => navigate("Studio")}
          />
        )}
      </main>
      <footer className="wrap">
        <span>
          <HardDrive size={14} />
          Video processing stays on this PC
        </span>
        <button onClick={() => setModal({ kind: "sources" })}>Sources &amp; refresh</button>
      </footer>
      <input
        ref={input}
        hidden
        type="file"
        multiple
        accept=".mp3,.wav,.flac,.m4a,.aac"
        aria-label="Choose local music"
        onChange={(e) => {
          const files = Array.from(e.target.files ?? []);
          e.target.value = "";
          void importFiles(files).catch(fail);
        }}
      />
      {modal && (
        <Dialog
          title={titles[modal.kind]}
          close={() => {
            setModal(null);
            setNotice(null);
          }}
        >
          {modalContent(modal)}
          {noticeView}
        </Dialog>
      )}
      {!modal && noticeView}
      {stage && (
        <div className="processing" role="status">
          <div className="card stack">
            <LoaderCircle className="spin lime" />
            <h3>{stage.message}</h3>
            <progress max={1} value={stage.progress} />
            <small>Local processing · {percent(stage.progress)}</small>
            {"cancelable" in stage && stage.cancelable && <CancelJob key={stage.id} id={stage.id} />}
          </div>
        </div>
      )}
    </>
  );
}

const root = document.getElementById("root");
if (!root) throw new Error("Missing app root");
root.addEventListener("click", (event) => {
  const link = event.target instanceof Element && event.target.closest<HTMLAnchorElement>("a[download]");
  if (!link || link.origin !== location.origin || !link.pathname.startsWith("/api/")) return;
  event.preventDefault();
  downloadFile(link.pathname);
});
createRoot(root).render(<App />);
