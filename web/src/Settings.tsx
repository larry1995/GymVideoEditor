import { useEffect, useState, type FormEvent } from "react";
import { Check, Cloud, Database, LoaderCircle, Plus, RefreshCw, Search, X } from "lucide-react";
import { QRCodeSVG } from "qrcode.react";
import {
  canRetry,
  clock,
  dateTime,
  flip,
  percent,
  problem,
  read,
  send,
  stopped,
  stopReason,
  videoCount,
} from "./api";
import { ClearState, External } from "./common";
import {
  genres,
  type Dashboard,
  type PhoneCheck,
  type Preferences,
  type Track,
  type Transfer,
  type Verification,
  type Videos,
} from "./types";

export function PreferencesPanel({
  state,
  tracks,
  save,
  immich,
}: {
  state: Dashboard;
  tracks: Track[];
  save: (prefs: Preferences) => void;
  immich: () => void;
}) {
  const [prefs, setPrefs] = useState(state.preferences);
  const [artist, setArtist] = useState("");
  const artists = Array.from(new Set(tracks.map((t) => t.artist).filter(Boolean))).sort();
  function add(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const name = artist.trim();
    if (name && !prefs.artists.includes(name)) setPrefs({ ...prefs, artists: [...prefs.artists, name] });
    setArtist("");
  }
  return (
    <div className="stack">
      <div>
        <h3>Favorite genres</h3>
        <div className="choices">
          {genres.map((g) => (
            <button
              key={g}
              aria-pressed={prefs.genres.includes(g)}
              onClick={() => setPrefs({ ...prefs, genres: flip(prefs.genres, g) })}
            >
              {g}
            </button>
          ))}
        </div>
      </div>
      <div>
        <h3>Favorite artists</h3>
        <form className="inline" onSubmit={add}>
          <input
            list="artists"
            aria-label="Favorite artist"
            placeholder="Artist name"
            value={artist}
            onChange={(e) => setArtist(e.target.value)}
          />
          <datalist id="artists">
            {artists.map((a) => (
              <option key={a} value={a!} />
            ))}
          </datalist>
          <button className="button" type="submit">
            <Plus />
            Add
          </button>
        </form>
        <div className="choices">
          {prefs.artists.map((a) => (
            <button key={a} onClick={() => setPrefs({ ...prefs, artists: flip(prefs.artists, a) })}>
              {a}
              <X size={13} />
            </button>
          ))}
        </div>
      </div>
      <label>
        Chart influence · {percent(prefs.popularity_weight)}
        <input
          type="range"
          min="0"
          max="1"
          step="0.05"
          value={prefs.popularity_weight}
          onChange={(e) => setPrefs({ ...prefs, popularity_weight: Number(e.target.value) })}
        />
      </label>
      <details>
        <summary>Blocked songs ({prefs.blocked.length})</summary>
        {prefs.blocked.length === 0 && <p>Open a track to block it from recommendations.</p>}
        {prefs.blocked.map((id) => {
          const track = tracks.find((t) => t.id === id);
          return (
            <div className="factor" key={id}>
              <span>
                {track
                  ? track.title + " · " + (track.artist || "")
                  : "Unavailable track " + id.slice(0, 6)}
              </span>
              <button
                className="text-button"
                onClick={() => setPrefs({ ...prefs, blocked: flip(prefs.blocked, id) })}
              >
                Restore
              </button>
            </div>
          );
        })}
      </details>
      <button className="button primary" onClick={() => save(prefs)}>
        <Check />
        Save preferences
      </button>
      <div className="detail-block">
        <h3>Video sources</h3>
        <div className="factor">
          <span>Immich · {state.immich.address ?? "Not connected"}</span>
          <button className="text-button" onClick={immich}>
            {state.immich.configured ? "Open" : "Connect"}
          </button>
        </div>
        <small>
          ACE-Step{" "}
          {state.ace
            ? "configured in Library"
            : "is off. Set ACE_STEP_URL to use an existing local server."}
        </small>
      </div>
      <small>
        Studio photo by{" "}
        <External href="https://unsplash.com/photos/a-man-lifting-a-barbell-in-a-dark-gym-t9DxAo7VOCg">
          Redd Francisco on Unsplash
        </External>
      </small>
    </div>
  );
}

export function SourcesPanel({ state, refresh }: { state: Dashboard; refresh: () => void }) {
  return (
    <div className="stack">
      <p>
        {state.daily
          ? "Feeds refresh daily or weekly while VideoEditor is running. Missed updates run at launch."
          : "Automatic refresh is disabled."}{" "}
        Failed refreshes keep the last successful snapshot.
      </p>
      <button className="button" disabled={state.refreshing} onClick={refresh}>
        <RefreshCw className={state.refreshing ? "spin" : ""} />
        Refresh enabled sources
      </button>
      {state.sources.map((source) => (
        <div key={source.id} className="source-info">
          <div>
            <External href={source.url}>{source.label}</External>
            <span className={"pill " + (source.error ? "warn" : source.refreshed ? "local" : "")}>
              {source.error
                ? "Refresh failed"
                : source.refreshed
                  ? source.count + " tracks"
                  : source.enabled
                    ? "Awaiting refresh"
                    : source.interval_hours
                      ? "Needs access"
                      : "Manual"}
            </span>
          </div>
          <p>{source.note}</p>
          {source.refreshed && (
            <small>
              {source.interval_hours === 24 ? "Daily" : "Weekly"} · {dateTime(source.refreshed)}
            </small>
          )}
          {source.error && <p className="error">{source.error}</p>}
        </div>
      ))}
    </div>
  );
}

function VerifyOriginal({ asset }: { asset: string }) {
  const [proof, setProof] = useState<Verification>();
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState("");
  async function verify() {
    setChecking(true);
    setError("");
    setProof(undefined);
    try {
      setProof(await send<Verification>("/immich/videos/" + asset + "/verify", "POST", null));
    } catch (err) {
      setError(problem(err));
    } finally {
      setChecking(false);
    }
  }
  return (
    <div className="verify-original">
      <button className="text-button" onClick={() => void verify()} disabled={checking}>
        {checking ? "Checking file…" : "Verify original"}
      </button>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {proof && (
        <p role="status">
          <strong>Matches Immich</strong> · {proof.filename}
          <br />
          {proof.size_bytes.toLocaleString()} bytes · {new Date(proof.created).toLocaleString()}
          {proof.camera && " · " + proof.camera}
          <br />
          <small>SHA-256 · {proof.sha256}</small>
        </p>
      )}
    </div>
  );
}

function PhoneSetup() {
  const [check, setCheck] = useState<PhoneCheck>();
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState("");
  async function lookup() {
    if (checking) return;
    setChecking(true);
    setError("");
    setCheck(undefined);
    try {
      setCheck(await read<PhoneCheck>("/immich/phone/status"));
    } catch (err) {
      setError(problem(err));
    } finally {
      setChecking(false);
    }
  }
  return (
    <details
      onToggle={(event) => {
        if (event.currentTarget.open) void lookup();
      }}
    >
      <summary>Connect an iPhone</summary>
      <button className="text-button" disabled={checking} onClick={() => void lookup()}>
        <RefreshCw size={15} className={checking ? "spin" : ""} />
        {checking ? "Checking this PC and Wi-Fi…" : "Recheck Wi-Fi"}
      </button>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {check && (
        <div className="phone-setup">
          <div className="row between">
            <span className={"pill " + (check.wifi_ping === "pong" ? "local" : "warn")}>
              {check.wifi_ping === "pong"
                ? "PC test passed"
                : check.wifi_ping === "denied"
                  ? "PC test blocked"
                  : "PC test failed"}
            </span>
            <small>{dateTime(check.checked)}</small>
          </div>
          <p role="status">{check.detail}</p>
          <QRCodeSVG
            title="Test Immich over Wi-Fi"
            value={check.address + "/api/server/ping"}
            size={176}
            marginSize={4}
            level="M"
          />
          <p>
            On the same trusted Wi-Fi, scan with Camera. Wait for <b>pong</b> in Safari before signing
            in.
          </p>
          <small>Server address for the Immich app</small>
          <strong>{check.address}</strong>
          <p>
            Use <b>Immich-Login.cmd</b> on this PC for your first login. In Photos, add one video to a
            personal album named <b>Gym_Raw</b>.
          </p>
          <p>
            In Immich, select only that album for backup. Turn on Album Sync, then enable backup. Keep
            the app open for the first upload.
          </p>
          <small>
            No response? Check Local Network permission and VPN policy. Run Start-Immich.cmd again if the
            Wi-Fi address changed.
          </small>
        </div>
      )}
    </details>
  );
}

function cameraTime(item: Videos["items"][number]): string {
  // Keep the camera's calendar day even when the browser is in another time zone.
  return (item.localDateTime ?? item.fileCreatedAt).slice(0, 16).replace("T", " ");
}

function cameraDay(item: Videos["items"][number]): string {
  return cameraTime(item).slice(0, 10);
}

function importLabel(transfer: Transfer | undefined): string {
  if (!transfer) return "Import";
  const { job } = transfer;
  if (job.status === "done") return "Open clip";
  if (!stopped(job)) return "Importing · " + percent(job.progress);
  if (!canRetry(job)) return "Import again";
  return job.status === "cancelled" ? "Cancelled · Retry" : "Failed · Retry";
}

export function ImmichPanel({
  state,
  refresh,
  choose,
  retry,
}: {
  state: Dashboard;
  refresh: () => Promise<void>;
  choose: (id: string, albumId: string) => void;
  retry: (item: Transfer) => void;
}) {
  const [loading, setLoading] = useState(false);
  const [results, setResults] = useState<Videos & { albumId: string; paged: boolean }>();
  const [query, setQuery] = useState("");
  const [scope, setScope] = useState("raw");
  const [day, setDay] = useState("");
  const [submitted, setSubmitted] = useState("");
  const sync = state.transfers;
  // Aliases share one content job. A label never authorizes a retry in another scope.
  const completed = new Set(
    sync.items.flatMap((t) =>
      t.direction === "import" && t.job.status === "done" && t.checksum ? [t.checksum] : [],
    ),
  );
  const albums = state.immich.albums;
  const canSearch = Boolean(albums) || scope === "all";
  const dates = [...new Set(results?.items.map(cameraDay))];
  const items = results?.items.filter((item) => !day || cameraDay(item) === day);
  const [error, setError] = useState("");
  const [settings, showSettings] = useState(!state.immich.configured);
  async function search(q: string, cursor: string | null) {
    if (scope === "raw" && !albums) return;
    const albumId = scope === "raw" && albums ? albums.raw : "";
    setLoading(true);
    setError("");
    try {
      const params = new URLSearchParams({ q, scope });
      if (cursor) params.set("cursor", cursor);
      const response = await read<Videos>("/immich/videos?" + params.toString());
      setSubmitted(q);
      if (!cursor) setDay("");
      setResults((prev) =>
        cursor && prev?.albumId === albumId
          ? {
              ...response,
              albumId,
              paged: true,
              items: [...prev.items, ...response.items],
              imported: [...prev.imported, ...response.imported],
            }
          : { ...response, albumId, paged: false },
      );
    } catch (err) {
      setError(problem(err));
    } finally {
      setLoading(false);
    }
  }
  useEffect(() => {
    if (!settings && state.immich.configured) {
      setResults(undefined);
      setQuery("");
      if (canSearch) void search("", null);
    }
  }, [settings, state.immich.configured, scope, albums?.raw]);
  useEffect(() => {
    if (settings || loading || scope !== "raw" || query || submitted || day || !results || results.paged)
      return;
    if (sync.found !== null && sync.found !== results.items.length) void search("", null);
  }, [sync.found]);
  async function syncNow() {
    setLoading(true);
    setError("");
    try {
      const scan = await send<{ completed: string[] }>("/immich/sync", "POST", null);
      // A verified local alias has no remote transfer. Keep the loaded pages and selected scope.
      const known = new Set(scan.completed);
      setResults((current) => {
        if (!current) return current;
        const imported = new Set(current.imported);
        for (const item of current.items) {
          if (known.has(item.checksum)) imported.add(item.id);
        }
        return { ...current, imported: [...imported] };
      });
      await refresh();
      if (!day && !submitted && !query && !results?.paged) await search("", null);
    } catch (err) {
      setError(problem(err));
    } finally {
      setLoading(false);
    }
  }
  async function linkAlbums() {
    setLoading(true);
    setError("");
    try {
      await send("/immich/albums", "PUT", null);
      await refresh();
      setScope("raw");
    } catch (err) {
      setError(problem(err));
    } finally {
      setLoading(false);
    }
  }
  async function connect(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setLoading(true);
    setError("");
    const form = new FormData(event.currentTarget);
    try {
      await send("/immich", "PUT", { url: form.get("url"), key: form.get("key") });
      await refresh();
      showSettings(false);
    } catch (err) {
      setError(problem(err));
    } finally {
      setLoading(false);
    }
  }
  async function forget() {
    try {
      await send("/immich", "DELETE", null);
      await refresh();
      setResults(undefined);
      setScope("raw");
      showSettings(true);
    } catch (err) {
      setError(problem(err));
    }
  }
  return (
    <div className="stack">
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {state.immich.error && (
        <p className="error" role="alert">
          {state.immich.error}
        </p>
      )}
      {state.immich.error && !state.immich.configured && state.immich.environment ? null : settings ? (
        <form className="stack" onSubmit={connect}>
          <p>
            Connect Immich to pick videos, or link your private training albums for automatic imports.
          </p>
          <label>
            Server address
            <input
              type="url"
              required
              name="url"
              defaultValue={state.immich.address ?? state.immich.managed_address}
              placeholder="https://photos.example.org"
            />
          </label>
          <label>
            Immich API key
            <input name="key" type="password" autoComplete="off" required />
          </label>
          <p>
            In Immich, open Account settings → API keys. Select asset.read, asset.view and
            asset.download. For training albums add album.read, albumAsset.create and asset.upload. The
            key is saved in the OS credential store.
          </p>
          <button className="button primary" disabled={loading} type="submit">
            {loading ? <LoaderCircle className="spin" /> : <Cloud />}Test and connect
          </button>
          <details>
            <summary>Set up a new Immich server on this PC</summary>
            <p>
              Run <code>infrastructure\immich\Start-Immich.cmd</code> in the VideoEditor folder. The
              launcher sets up <External href={state.immich.managed_address}>local Immich</External> and
              connects the editor. Use <code>Immich-Login.cmd</code> to see the initial sign-in details.
              Use your existing server address above if you already have one.
            </p>
          </details>
        </form>
      ) : (
        <>
          <div className="factor">
            <External href={state.immich.address!}>{state.immich.address}</External>
            {!state.immich.environment && (
              <button className="text-button" onClick={forget}>
                Disconnect
              </button>
            )}
          </div>
          {albums ? (
            <div className="immich-sync">
              <div className="row between">
                <b>Gym_Raw</b>
                <button className="text-button" onClick={() => void syncNow()} disabled={loading}>
                  <RefreshCw size={15} />
                  Sync now
                </button>
              </div>
              <p>
                {sync.automatic
                  ? "Checks every minute while VideoEditor runs."
                  : "Automatic import is off."}{" "}
                Send finished videos to Gym_Edited from Exports.
              </p>
              {sync.scanned && (
                <small>
                  Last check · {dateTime(sync.scanned)}
                  {sync.found !== null ? " · " + videoCount(sync.found) : ""}
                </small>
              )}
              {sync.error && <p className="error">{sync.error}</p>}
            </div>
          ) : (
            <div className="immich-sync">
              <p>
                Link private albums named Gym_Raw and Gym_Edited. This enables automatic imports from
                Gym_Raw and manual returns to Gym_Edited.
              </p>
              <button className="text-button" disabled={loading} onClick={() => void linkAlbums()}>
                Link training albums
              </button>
              {!canSearch && (
                <button className="text-button" onClick={() => setScope("all")} disabled={loading}>
                  All videos
                </button>
              )}
            </div>
          )}
          {albums && state.immich.address === state.immich.managed_address && <PhoneSetup />}
          {sync.items.length > 0 && (
            <details open={sync.items.some((t) => stopped(t.job))}>
              <summary>Transfer history ({sync.items.length})</summary>
              <div className="transfer-list">
                {sync.items.map((item) => (
                  <div key={item.job.id}>
                    <div className="row between">
                      <b className="truncate" title={item.name}>
                        {item.name}
                      </b>
                      {canRetry(item.job) ? (
                        <button className="text-button" onClick={() => retry(item)}>
                          Retry
                        </button>
                      ) : stopped(item.job) ? null : (
                        <small>
                          {item.job.status === "done" ? "Verified" : percent(item.job.progress)}
                        </small>
                      )}
                    </div>
                    <small>
                      {item.direction === "import" ? "From Immich" : "To Gym_Edited"} ·{" "}
                      {dateTime(item.updated)} · Attempt {item.attempts}
                    </small>
                    {item.job.status !== "done" && (
                      <p className={stopped(item.job) ? "error" : ""}>{stopReason(item.job)}</p>
                    )}
                    {item.direction === "import" && item.job.status === "done" && (
                      <VerifyOriginal asset={item.resource} />
                    )}
                  </div>
                ))}
              </div>
            </details>
          )}
          {albums && (
            <div className="segmented">
              <button aria-pressed={scope === "raw"} onClick={() => setScope("raw")} disabled={loading}>
                Gym_Raw
              </button>
              <button aria-pressed={scope === "all"} onClick={() => setScope("all")} disabled={loading}>
                All videos
              </button>
            </div>
          )}
          <form
            className="inline"
            onSubmit={(e) => {
              e.preventDefault();
              void search(query, null);
            }}
          >
            <input
              type="search"
              aria-label="Video filename"
              disabled={!canSearch}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Filename"
            />
            <button className="button" disabled={!canSearch || loading}>
              <Search />
              Search
            </button>
          </form>
          {dates.length > 0 && (
            <select
              aria-label="Training session date"
              value={day}
              onChange={(e) => setDay(e.target.value)}
            >
              <option value="">All loaded session dates</option>
              {dates.map((date) => (
                <option key={date}>{date}</option>
              ))}
            </select>
          )}
          {results?.items.length === 0 && (
            <ClearState
              title="No videos found"
              text={
                albums && scope === "raw"
                  ? "Add a video to Gym_Raw on your iPhone, then sync."
                  : "Check your search or add a video to Immich."
              }
            />
          )}
          <div className="asset-grid">
            {results &&
              items?.map((item) => {
                const transfer = sync.items.find(
                  (t) =>
                    t.direction === "import" && t.resource === item.id && t.album_id === results.albumId,
                );
                const imported = results.imported.includes(item.id) || completed.has(item.checksum);
                return (
                  <button
                    className="asset"
                    key={item.id}
                    disabled={transfer?.job.status === "running" || transfer?.job.status === "queued"}
                    onClick={() =>
                      !imported && transfer && canRetry(transfer.job)
                        ? retry(transfer)
                        : choose(item.id, results.albumId)
                    }
                  >
                    <img src={"/api/immich/videos/" + item.id + "/thumbnail"} alt="" loading="lazy" />
                    <b title={item.originalFileName}>{item.originalFileName}</b>
                    <small>{cameraTime(item)}</small>
                    {typeof item.duration === "number" && <small>{clock(item.duration / 1000)}</small>}
                    <small>{imported ? "Open clip" : importLabel(transfer)}</small>
                  </button>
                );
              })}
          </div>
          {loading && <LoaderCircle className="spin" />}
          {results?.next && (
            <button
              className="button"
              disabled={loading}
              onClick={() => search(submitted, results.next)}
            >
              Load more
            </button>
          )}
        </>
      )}
      <small>
        <Database size={13} /> VideoEditor never changes or deletes the originals in Immich.
      </small>
    </div>
  );
}

export function AcePanel({ generate }: { generate: (prompt: string, duration: number) => void }) {
  return (
    <form
      className="stack"
      onSubmit={(event) => {
        event.preventDefault();
        const data = new FormData(event.currentTarget);
        generate(String(data.get("prompt")), Number(data.get("duration")));
      }}
    >
      <p>
        Optional instrumental generation on your local ACE-Step server. Generated tracks are labeled in
        the library.
      </p>
      <label>
        Describe the music
        <textarea name="prompt" maxLength={400} rows={3} required />
      </label>
      <label>
        Seconds
        <input name="duration" type="number" min="15" max="120" defaultValue={60} required />
      </label>
      <button className="button primary" type="submit">
        Generate instrumental
      </button>
    </form>
  );
}
