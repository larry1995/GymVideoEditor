import { StudioVideo, StudioAudio } from "./Playback";
import { useEffect, useRef, useState } from "react";
import {
  AudioLines,
  ChartNoAxesColumnIncreasing,
  Check,
  ChevronDown,
  Download,
  Disc3,
  Film,
  FileMusic,
  Headphones,
  Link2,
  ListMusic,
  Mic,
  Music2,
  Pause,
  Play,
  Plus,
  Search,
  Settings2,
  Shuffle,
  Sparkles,
  Upload,
  Volume2,
} from "lucide-react";
import { clock, percent, problem, read, send } from "./api";
import { Artwork, ClearState, External, SignalBars } from "./common";
import { InboxScan } from "./LibrarySync";
import {
  initialSettings,
  platforms,
  type Analysis,
  type Clip,
  type Dashboard,
  type Edit,
  type Match,
  type Matches,
  type MusicActions,
  type Platform,
  type Track,
} from "./types";
import "./soundtrack.css";

interface SoundtrackProps {
  clip: Clip | undefined;
  state: Dashboard;
  tracks: Track[];
  actions: MusicActions;
  refreshTracks: () => Promise<void>;
  choose: (id: string) => void;
  importVideo: (file: File) => void;
  exportTrack: (
    clip: Clip,
    track: Track,
    volume: number,
    permission: boolean,
    platform: Platform,
  ) => void;
  suspended: boolean;
}

const filters = { trending: "流行榜单", local: "本地歌曲", downloads: "可下载整曲" };
type Channel = "ai" | keyof typeof filters;

function inChannel(track: Track, channel: Channel) {
  if (track.blocked) return false;
  if (channel === "ai") return track.local && track.ai_music;
  if (track.ai_music) return false;
  if (channel === "local") return track.local;
  if (channel === "downloads") return !!track.download;
  return track.sources.some((credit) => credit.rank !== null);
}

function useRecommendations(clip: Clip | undefined, tracks: Track[], channel: Channel, query: string) {
  const [excluded, setExcluded] = useState<string[]>([]);
  const [result, setResult] = useState<Matches>();
  const [error, setError] = useState("");
  const filtered = query.toLocaleLowerCase().trim();
  const ranked = !!clip && channel !== "ai" && !filtered;
  useEffect(() => {
    let current = true;
    setResult(undefined);
    setError("");
    if (!clip || !ranked) return;
    send<Matches>("/clips/" + clip.id + "/matches", "POST", {
      settings: initialSettings,
      pool: channel,
      exclude: excluded,
    })
      .then((value) => {
        if (current) setResult(value);
      })
      .catch((reason) => {
        if (current) setError(problem(reason));
      });
    return () => {
      current = false;
    };
  }, [clip?.id, tracks, channel, ranked, excluded]);

  const picks = ranked
    ? (result?.matches ?? [])
        .map((m) => tracks.find((t) => t.id === m.track.id))
        .filter((t): t is Track => !!t && inChannel(t, channel))
    : tracks.filter(
        (t) =>
          inChannel(t, channel) &&
          [t.title, t.artist, ...t.genres].join(" ").toLocaleLowerCase().includes(filtered),
      );
  return {
    picks,
    ranked,
    error,
    loading: ranked && !result && !error,
    matches: ranked ? result?.matches : undefined,
    more: () => {
      setResult(undefined);
      setExcluded(picks.length ? [...excluded, ...picks.map((t) => t.id)] : []);
    },
    reset: () => setExcluded([]),
  };
}

type Cue = Pick<Edit["sync"], "start" | "accent">;
interface Playback {
  key: string;
  cue: Cue;
  analysis: Analysis;
}

function useAudition(
  clip: Clip | undefined,
  track: Track | undefined,
  volume: number,
  suspended: boolean,
) {
  const video = useRef<HTMLVideoElement>(null);
  const audio = useRef<HTMLAudioElement>(null);
  const requested = useRef<string | null>(null);
  const [timing, setTiming] = useState<Playback>();
  const [original, setOriginal] = useState(false);
  const [playing, setPlaying] = useState(false);
  const [position, setPosition] = useState(0);
  const [error, setError] = useState("");
  const key = [clip?.id, track?.id, track?.local_name, track?.updated].join("/");
  const short = !!clip && !!track?.local && (track.duration ?? 0) + 0.001 < clip.analysis.duration;
  const paired = !!clip && !!track?.local && !short;
  const current = timing?.key === key ? timing : undefined;
  const elapsed = clip && paired ? clip.analysis.duration : (track?.duration ?? 0);

  function pause() {
    requested.current = null;
    video.current?.pause();
    audio.current?.pause();
    setPlaying(false);
  }
  function playbackError(reason: unknown) {
    // Switching sources cancels the previous play request.
    if (reason instanceof DOMException && reason.name === "AbortError") return;
    pause();
    setError(problem(reason));
  }
  function align() {
    const v = video.current;
    const a = audio.current;
    if (!paired || !current || !a || !v) return;
    const target = current.cue.start + v.currentTime;
    if (Math.abs(a.currentTime - target) > 0.12) a.currentTime = target;
    a.volume = volume * v.volume;
    a.muted = original || v.muted;
    a.playbackRate = v.playbackRate;
  }
  function accompany() {
    const v = video.current;
    const a = audio.current;
    if (!v || !a || !paired || !current || v.paused || v.seeking) return;
    align();
    if (a.paused) void a.play().catch(playbackError);
  }
  function play() {
    const player = paired ? video.current : audio.current;
    const music = audio.current;
    if (!current || !track || suspended) return;
    if (!player || !music) {
      requested.current = track.id;
      return;
    }
    setError("");
    if (player.ended) player.currentTime = 0;
    if (!paired) video.current?.pause();
    if (paired && !original) {
      align();
      if (music.seeking || music.readyState < HTMLMediaElement.HAVE_FUTURE_DATA) {
        requested.current = track.id;
        return;
      }
    }
    requested.current = null;
    void player.play().catch(playbackError);
  }
  function resumeAudition() {
    // WebKit can finish a buffered seek without another canplay event.
    if (track && requested.current === track.id) play();
  }
  useEffect(() => {
    if (suspended) pause();
  }, [suspended]);
  useEffect(() => {
    let live = true;
    const v = video.current;
    const a = audio.current;
    setError("");
    setTiming(undefined);
    setOriginal(false);
    setPlaying(false);
    setPosition(paired ? (v?.currentTime ?? 0) : 0);
    if (track?.local) {
      const cue =
        paired && clip
          ? read<Cue>("/clips/" + clip.id + "/timing/" + track.id)
          : Promise.resolve({ start: 0, accent: null });
      Promise.all([cue, read<Analysis>("/tracks/" + track.id + "/analysis")])
        .then(([offset, analysis]) => {
          if (live) setTiming({ key, cue: offset, analysis });
        })
        .catch((reason) => {
          if (live) playbackError(reason);
        });
    }
    return () => {
      live = false;
      v?.pause();
      a?.pause();
    };
  }, [key]);
  useEffect(() => {
    if (!current || suspended) return;
    align();
    if (requested.current === track?.id) {
      play();
    } else accompany();
  }, [current, suspended]);
  useEffect(() => {
    align();
  }, [volume, original]);

  function audition(song: Track) {
    if (song.id === track?.id && current) {
      setOriginal(false);
      if (playing && !original) pause();
      else play();
      return;
    }
    pause();
    requested.current = song.local ? song.id : null;
  }
  function seek(fraction: number) {
    const player = paired ? video.current : audio.current;
    if (player && current) {
      player.currentTime = fraction * elapsed;
      setPosition(player.currentTime);
    }
  }
  const interval = current?.analysis.curve_interval ?? 1;
  const offset = current?.cue.start ?? 0;
  const bars =
    current?.analysis.energy_curve.slice(
      Math.floor(offset / interval),
      Math.ceil((offset + elapsed) / interval),
    ) ?? [];
  const audioPlayer = track?.local && (
    <StudioAudio
      key={key}
      ref={audio}
      preload="auto"
      src={"/api/tracks/" + track.id + "/audio"}
      onCanPlay={resumeAudition}
      onSeeked={resumeAudition}
      onTimeUpdate={(e) => {
        if (!paired) setPosition(e.currentTarget.currentTime);
      }}
      onPlaying={() => setPlaying(true)}
      onPause={() => setPlaying(false)}
      onError={() => playbackError(new Error("音频读取失败，请在 Library 中检查文件。"))}
    />
  );
  const videoPlayer = clip && (
    <StudioVideo
      key={clip.id}
      ref={video}
      controls
      playsInline
      preload="auto"
      aria-label="训练视频预览"
      onCanPlay={resumeAudition}
      src={"/api/clips/" + clip.id + "/preview"}
      onPlaying={() => {
        if (!paired) audio.current?.pause();
        else if (!original && !current && track) {
          video.current?.pause();
          requested.current = track.id;
        } else accompany();
      }}
      onPause={() => {
        if (paired) audio.current?.pause();
      }}
      onWaiting={() => {
        if (paired) audio.current?.pause();
      }}
      onSeeking={() => {
        if (paired) audio.current?.pause();
      }}
      onSeeked={() => {
        align();
        accompany();
      }}
      onRateChange={align}
      onVolumeChange={align}
      onTimeUpdate={(e) => {
        const v = e.currentTarget;
        if (paired) {
          setPosition(v.currentTime);
          if (!v.seeking && !v.paused) align();
        }
      }}
      onError={() => playbackError(new Error("视频预览读取失败，请重新导入。"))}
    />
  );
  return {
    audioPlayer,
    videoPlayer,
    pause,
    audition,
    error,
    playing,
    current,
    position,
    seek,
    bars,
    elapsed,
    original,
    setOriginal,
    paired,
    short,
  };
}

function Sleeve({ track }: { track: Track }) {
  if (!track.ai_music) return <Artwork track={track} />;
  const style = track.genres.find((g) => g !== "AI Music");
  const variant = style === "Phonk" ? "ember" : style === "Hip-Hop" ? "iris" : "alpine";
  return (
    <span className={"ai-sleeve " + variant} aria-hidden="true">
      <Disc3 />
    </span>
  );
}

function trackInfo(track: Track) {
  const chart = track.sources.find((s) => s.rank !== null);
  const style = track.genres.find((g) => g !== "AI Music");
  const name = track.ai_music ? (track.artist === "ACE-Step" ? "ACE-Step" : style) : track.artist;
  return [
    name,
    chart && chart.platform + " #" + chart.rank,
    track.bpm && track.bpm + " BPM",
    track.duration && clock(track.duration).slice(0, 5),
  ]
    .filter(Boolean)
    .join(" · ");
}

function PickRow({
  track,
  match,
  chosen,
  playing,
  onPick,
  inspect,
}: {
  track: Track;
  match: Match | undefined;
  chosen: boolean;
  playing: boolean;
  onPick: () => void;
  inspect: () => void;
}) {
  const verb = track.local ? (playing ? "暂停 " : "试听 ") : "选择 ";
  return (
    <div className={"song-option" + (chosen ? " active" : "")}>
      <button
        className="choose-song"
        aria-pressed={chosen}
        aria-label={verb + track.title}
        title={track.title}
        onClick={onPick}
      >
        <Sleeve track={track} />
        <span className="song-wording">
          <strong className="truncate">{track.title}</strong>
          <small className="truncate">{trackInfo(track)}</small>
        </span>
        <span className="song-state">
          {match ? Math.round(match.score) + " 分" : null}
          <small>{track.local ? "可试听" : track.download ? "整曲下载" : "需关联"}</small>
        </span>
        <span className="song-play">
          {track.local ? playing ? <Pause /> : <Play /> : chosen ? <Check /> : <Plus />}
        </span>
      </button>
      <button className="icon" aria-label={"曲目详情 " + track.title} title="曲目详情" onClick={inspect}>
        <Settings2 />
      </button>
    </div>
  );
}

function SaveAudio({ track }: { track: Track }) {
  const base = "/api/tracks/" + track.id;
  const format = track.local_name?.split(".").pop()?.toUpperCase();
  return (
    <div className="save-audio">
      <a className="button" href={base + "/original"} download>
        <Download /> 下载{format ? " " + format : "音频"}
      </a>
      {track.origin && track.lossless?.local && format !== track.lossless.format && (
        <a className="button" href={base + "/lossless"} download>
          <FileMusic /> 下载 {track.lossless.format}
        </a>
      )}
      {format !== "MP3" && (
        <a className="button" href={base + "/mp3"} download title="MP3 · 160 kbps">
          <FileMusic /> 下载 MP3
        </a>
      )}
    </div>
  );
}

function ObtainTrack({ track, inspect, link }: { track: Track; inspect: () => void; link: () => void }) {
  const source = track.sources.find((s) => s.url);
  if (track.download) {
    return (
      <div className="obtain">
        <p>请先查看使用条款。部分发行方要求注册或订阅后才能下载。</p>
        <button className="button primary" onClick={inspect}>
          <Download /> 查看条款和下载格式
        </button>
      </div>
    );
  }
  return (
    <div className="obtain">
      <p>当前只有榜单信息。关联你有权使用的音频后，就能试听、下载或混音。</p>
      <div className="actions">
        {source?.url && <External href={source.url}>在 {source.platform} 查看</External>}
        <button className="button" onClick={link}>
          <Link2 /> 关联本地音频
        </button>
      </div>
    </div>
  );
}

export function Soundtrack({
  clip: source,
  state,
  tracks,
  actions,
  refreshTracks,
  choose,
  importVideo,
  exportTrack,
  suspended,
}: SoundtrackProps) {
  const file = useRef<HTMLInputElement>(null);
  const [solo, setSolo] = useState(false);
  const clip = solo ? undefined : source;
  const [channel, setChannel] = useState<Channel>(() =>
    tracks.some((t) => inChannel(t, "ai")) ? "ai" : "trending",
  );
  const [query, setQuery] = useState("");
  const [picked, setPicked] = useState<string>();
  const [volume, setVolume] = useState(0.65);
  const [consent, setConsent] = useState<string>();
  const [platform, setPlatform] = useState<Platform>("Instagram Reels");
  const suggestions = useRecommendations(clip, tracks, channel, query);
  const { picks, matches, loading, ranked } = suggestions;
  const song = tracks.find((t) => t.id === picked && !t.blocked) ?? picks[0];
  const player = useAudition(clip, song, volume, suspended);
  const isAI = channel === "ai";
  const permissionKey = [clip?.id, song?.id, song?.local_name, song?.updated].join("/");
  const permitted = consent === permissionKey;
  const latest = state.edits.find(
    (e) =>
      e.sha256 &&
      e.original_sha256 &&
      e.clip_id === clip?.id &&
      e.track_id === song?.id &&
      e.mode === "local" &&
      e.music_volume === volume &&
      e.aspect === "source" &&
      e.cut.start === 0 &&
      Math.abs(e.cut.duration - (clip?.analysis.duration ?? 0)) < 0.001 &&
      e.sync.start === player.current?.cue.start,
  );
  function reset() {
    player.pause();
    setConsent(undefined);
    setPicked(undefined);
  }
  function switchTo(next: Channel) {
    if (next === channel && !query) return;
    reset();
    setChannel(next);
    setQuery("");
    suggestions.reset();
  }
  function select(t: Track) {
    if (t.id !== song?.id) setConsent(undefined);
    setPicked(t.id);
    player.audition(t);
  }
  function inspect(t: Track) {
    player.pause();
    if (t.download) setPicked(t.id);
    actions.modal({ kind: "track", id: t.id, match: matches?.find((m) => m.track.id === t.id) });
  }
  const headline = isAI ? "AI 配乐" : "AI Music Matching";
  return (
    <div className="page soundtrack" lang="zh-CN">
      <div className="heading">
        <h1>选配乐</h1>
        <div className="actions">
          {source && (
            <label className="recents">
              <Film size={17} />
              <select
                aria-label="选择训练视频"
                value={clip?.id ?? ""}
                onChange={(event) => {
                  player.pause();
                  setConsent(undefined);
                  suggestions.reset();
                  setSolo(!event.target.value);
                  if (event.target.value) choose(event.target.value);
                }}
              >
                <option value="">只听整首歌</option>
                {state.clips.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name}
                  </option>
                ))}
              </select>
              <ChevronDown size={14} />
            </label>
          )}
          <input
            type="file"
            aria-label="导入训练视频"
            hidden
            ref={file}
            accept="video/*,.mkv,.avi,.m4v"
            onChange={(e) => {
              const item = e.target.files?.[0];
              if (item) {
                reset();
                setSolo(false);
                suggestions.reset();
                importVideo(item);
              }
              e.target.value = "";
            }}
          />
          <button className="button" onClick={() => file.current?.click()}>
            <Upload />
            导入视频
          </button>
          <button className="button" onClick={() => actions.importAudio(null)}>
            <Plus />
            导入歌曲
          </button>
        </div>
      </div>
      <div className="music-grid">
        <section className="card listen" aria-label="试听台">
          <div className="monitor-head">
            <span className="row truncate">
              <Headphones size={18} />
              {clip ? "全片试听" : "单曲试听"}
              {clip && <small>{clock(clip.analysis.duration).slice(0, 5)}</small>}
            </span>
            {clip && (
              <div className="segmented">
                <button
                  aria-pressed={!player.original && player.paired}
                  disabled={!player.paired}
                  onClick={() => player.setOriginal(false)}
                >
                  <Music2 />
                  配乐
                </button>
                <button
                  aria-pressed={player.original || !player.paired}
                  disabled={!player.paired}
                  onClick={() => player.setOriginal(true)}
                >
                  <Mic />
                  原声
                </button>
              </div>
            )}
          </div>
          {player.videoPlayer ?? (
            <div className="no-video">
              <div>
                <AudioLines size={38} />
                <h2>先听歌，或配上画面</h2>
                <p>导入视频后会按动作节奏推荐歌曲。</p>
                <button className="button primary" onClick={() => file.current?.click()}>
                  <Upload />
                  导入视频
                </button>
              </div>
            </div>
          )}
          {player.audioPlayer}
          <div className="listen-deck">
            <div className="now">
              {song && <Sleeve track={song} />}
              <div className="song-wording">
                <strong className="truncate">{song?.title ?? "选择一首歌"}</strong>
                <small className="truncate">{song ? trackInfo(song) : "试听和下载"}</small>
              </div>
              {song?.local && (
                <button
                  className="transport"
                  disabled={!player.current}
                  onClick={() => select(song)}
                  aria-label={player.playing && !player.original ? "暂停试听" : "开始试听"}
                >
                  {player.playing && !player.original ? <Pause /> : <Play />}
                </button>
              )}
            </div>
            {player.error && (
              <p role="alert" className="error">
                {player.error}
              </p>
            )}
            {song?.local &&
              (player.current ? (
                <>
                  <SignalBars
                    values={player.bars}
                    onSeek={player.seek}
                    label="试听进度"
                    position={player.position / player.elapsed}
                    marks={[]}
                    focus={
                      player.paired && clip && player.current.cue.accent !== null
                        ? clip.analysis.focus / player.elapsed
                        : null
                    }
                  />
                  <div className="row between song-clock">
                    <small>
                      {clock(player.position)} / {clock(player.elapsed)}
                    </small>
                    {player.paired && <small>音乐从 {clock(player.current.cue.start)} 开始</small>}
                  </div>
                </>
              ) : (
                !player.error && <small>正在读取音频与卡点…</small>
              ))}
            {player.paired && (
              <label className="music-level">
                <Volume2 size={16} />
                配乐音量
                <input
                  aria-label="配乐音量"
                  type="range"
                  min="0.05"
                  max="1"
                  step="0.05"
                  value={volume}
                  onChange={(e) => setVolume(Number(e.target.value))}
                />
                <span>{percent(volume)}</span>
              </label>
            )}
            {player.short && (
              <p className="error">这首歌短于视频。可单独试听和下载，换首更长的歌即可保留完整动作。</p>
            )}
            {song && !song.local && (
              <ObtainTrack
                track={song}
                inspect={() => inspect(song)}
                link={() => {
                  setPicked(song.id);
                  actions.importAudio(song.id);
                }}
              />
            )}
          </div>
        </section>

        <div className="music-side">
          <section className="card picker" aria-label="曲目选择">
            <div className="music-tabs">
              <button aria-pressed={isAI} onClick={() => switchTo("ai")}>
                <Sparkles />
                AI 配乐
              </button>
              <button aria-pressed={!isAI} onClick={() => switchTo("trending")}>
                <ChartNoAxesColumnIncreasing />
                AI Music Matching
              </button>
            </div>
            <div className="finder">
              {isAI ? (
                <div className="row between">
                  <h2>
                    <AudioLines />
                    原创器乐
                  </h2>
                  {state.ace && (
                    <button className="text-button" onClick={() => actions.modal({ kind: "ace" })}>
                      <Sparkles size={16} /> ACE-Step 生成
                    </button>
                  )}
                </div>
              ) : (
                <>
                  <div className="choices">
                    {(Object.keys(filters) as (keyof typeof filters)[]).map((item) => (
                      <button key={item} aria-pressed={item === channel} onClick={() => switchTo(item)}>
                        {filters[item]}
                      </button>
                    ))}
                  </div>
                  <label className="song-search">
                    <Search size={16} />
                    <input
                      type="search"
                      placeholder="搜索歌名、歌手或曲风"
                      aria-label="搜索匹配歌曲"
                      value={query}
                      onChange={(event) => {
                        reset();
                        setQuery(event.target.value);
                      }}
                    />
                  </label>
                  {channel === "local" && <InboxScan refreshTracks={refreshTracks} />}
                </>
              )}
              <div className="match-note">
                <small>
                  {isAI
                    ? "点击曲目试听，切歌时保留画面进度。"
                    : query.trim()
                      ? "搜索结果 · " + picks.length + " 首"
                      : !clip
                        ? "导入训练视频后可按动作匹配。"
                        : channel === "trending"
                          ? "参考动作、曲风与榜单排名，未关联歌曲仅有榜单信息。"
                          : "按节奏、强度、曲风与可用长度匹配。"}
                </small>
                {ranked && (
                  <button
                    className="text-button"
                    disabled={loading}
                    onClick={() => {
                      reset();
                      suggestions.more();
                    }}
                  >
                    <Shuffle size={14} />
                    {picks.length ? "换一批" : "重置"}
                  </button>
                )}
              </div>
              {loading && <p role="status">正在匹配歌曲…</p>}
              {suggestions.error && (
                <p className="error" role="alert">
                  {suggestions.error}
                </p>
              )}
              <div className="song-options" aria-label={headline}>
                {picks.map((t) => (
                  <PickRow
                    key={t.id}
                    track={t}
                    match={matches?.find((item) => item.track.id === t.id)}
                    chosen={t.id === song?.id}
                    playing={t.id === song?.id && player.playing && !player.original}
                    onPick={() => select(t)}
                    inspect={() => inspect(t)}
                  />
                ))}
              </div>
              {!loading && !suggestions.error && !picks.length && (
                <ClearState
                  title={isAI ? "还没有 AI 配乐" : "没有符合条件的歌曲"}
                  text={
                    isAI
                      ? "可导入带 AI Music 曲风标签的音频，或在本机配置 ACE-Step。"
                      : "改用其他分类、搜索曲名，或刷新音乐来源。"
                  }
                >
                  {isAI ? (
                    <button className="button" onClick={() => actions.importAudio(null)}>
                      导入音频
                    </button>
                  ) : (
                    <button className="button" onClick={() => actions.modal({ kind: "sources" })}>
                      音乐来源
                    </button>
                  )}
                </ClearState>
              )}
            </div>
          </section>
          {song && (
            <section className="card music-save" aria-label="下载所选版本">
              <div className="row between">
                <h2>
                  <Download />
                  下载
                </h2>
                <span className="truncate">{song.title}</span>
              </div>
              {song.local ? (
                <>
                  <SaveAudio track={song} />
                  {song.origin && (
                    <External href={song.origin.terms}>查看音乐使用条款与署名要求</External>
                  )}
                  {clip && player.paired && (
                    <>
                      <label className="check">
                        <input
                          type="checkbox"
                          checked={permitted}
                          onChange={(event) =>
                            setConsent(event.target.checked ? permissionKey : undefined)
                          }
                        />
                        我有权在这段视频中使用所选音乐
                      </label>
                      <button
                        className="button primary"
                        disabled={!permitted || !player.current}
                        onClick={() => {
                          player.pause();
                          exportTrack(clip, song, volume, permitted, platform);
                        }}
                      >
                        <Download />
                        合成并下载配乐 MP4
                      </button>
                      {latest && (
                        <div className="actions">
                          <a
                            download
                            className="text-button"
                            href={"/api/exports/" + latest.id + "/download"}
                          >
                            重新下载配乐版
                          </a>
                          <a
                            download
                            className="text-button"
                            href={"/api/exports/" + latest.id + "/original-sound"}
                          >
                            下载原声版 MP4
                          </a>
                        </div>
                      )}
                      <small>保留完整画面和现场声音。导出时，器械声较响的地方会自动降低配乐音量。</small>
                    </>
                  )}
                </>
              ) : (
                <>
                  {song.download ? (
                    <>
                      <External href={song.download.url}>打开发行方下载页</External>
                      <small>将歌曲保存到 Music/Inbox，再到「本地歌曲」点「扫描新歌」。</small>
                    </>
                  ) : (
                    <p>暂时没有可下载的音频。可导出原声视频和卡点指南，在平台内添加这首歌。</p>
                  )}
                  {clip && (
                    <div className="guide-actions">
                      <select
                        aria-label="加歌平台"
                        value={platform}
                        onChange={(e) => setPlatform(e.target.value as Platform)}
                      >
                        {platforms.map((p) => (
                          <option key={p}>{p}</option>
                        ))}
                      </select>
                      <button
                        className="button"
                        onClick={() => {
                          player.pause();
                          exportTrack(clip, song, volume, false, platform);
                        }}
                      >
                        <ListMusic />
                        导出原声与指南
                      </button>
                    </div>
                  )}
                </>
              )}
            </section>
          )}
        </div>
      </div>
    </div>
  );
}
