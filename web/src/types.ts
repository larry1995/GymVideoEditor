export const genres = [
  "Phonk",
  "Hardstyle",
  "Hip-Hop",
  "Rap",
  "Pop",
  "Rock",
  "EDM",
  "Cinematic",
  "R&B",
  "Chinese Pop",
  "J-Pop",
  "K-Pop",
] as const;
export const exercises = [
  "Squat",
  "Bench press",
  "Deadlift",
  "Overhead press",
  "General training",
] as const;
export const platforms = ["Instagram Reels", "TikTok", "YouTube Shorts"] as const;
export type Genre = (typeof genres)[number];
export type Exercise = (typeof exercises)[number];
export type Platform = (typeof platforms)[number];
export type Page = "Studio" | "Music" | "Discover" | "Library" | "Exports";
export type Mode = "local" | "social";
export type Pool = "all" | "local" | "trending" | "downloads";
export type Aspect = "source" | "portrait";

export interface Preferences {
  artists: string[];
  genres: Genre[];
  blocked: string[];
  popularity_weight: number;
}
export interface Song {
  title: string;
  artist: string | null;
  genres: string[];
  release_date: string | null;
  language: string | null;
  bpm: number | null;
  duration: number | null;
  energy: number | null;
  cue: number | null;
  artwork: string | null;
}
export interface Credit {
  source: string;
  platform: string;
  updated: string;
  url: string | null;
  as_of: string | null;
  rank: number | null;
  popularity: number | null;
}
export interface MusicSource {
  url: string;
  terms: string;
  notice: string;
  credit: string;
}
export interface Track extends Song {
  id: string;
  ai_music: boolean;
  sources: Credit[];
  updated: string;
  local: boolean;
  local_name: string | null;
  album?: string | null;
  library_format?: string | null;
  needs_scan?: boolean;
  lossless?: { format: "WAV" | "FLAC"; size_bytes: number; local: boolean } | null;
  local_cover?: string | null;
  download: MusicSource | null;
  origin: MusicSource | null;
  blocked: boolean;
  category: string | null;
  analysis_summary: string | null;
  uses: number;
  styles: string[];
  popularity_score: number | null;
}
export interface LibraryStatus {
  enabled: boolean;
  automatic: boolean;
  musicbrainz: boolean;
  busy: boolean;
  updated: string | null;
  navidrome_url: string | null;
  ready: number;
  duplicates: number;
  review: number;
  errors: number;
  issues: { name: string; state: "review" | "error"; message: string }[];
  message: string | null;
}
export interface Source {
  id: string;
  label: string;
  interval_hours: number | null;
  note: string;
  refreshed: string | null;
  url: string;
  count: number;
  enabled: boolean;
  error: string | null;
}
export interface Analysis {
  beats: number[];
  downbeats: number[];
  onsets: number[];
  drops: number[];
  choruses: number[];
  energy_curve: number[];
  curve_interval: number;
  duration: number;
  segments: { start: number; length: number; score: number }[];
}
export interface Clip {
  id: string;
  name: string;
  created: string;
  analysis: {
    exercise: Exercise;
    width: number;
    height: number;
    duration: number;
    has_audio: boolean;
    intensity: number;
    speed: number;
    atmosphere: string;
    motion: number[];
    reps: { start: number; effort: number; lockout: number; end: number }[];
    impacts: number[];
    focus: number;
    focus_kind: string;
    protected_start: number;
    protected_end: number;
    pose_coverage: number;
    note: string;
  };
}
export interface Settings {
  target: number | null;
  exercise: Exercise | null;
  intensity: number | null;
  focus: number | null;
  keep_start: number | null;
  keep_end: number | null;
}
export const initialSettings: Settings = {
  target: null,
  exercise: null,
  intensity: null,
  focus: null,
  keep_start: null,
  keep_end: null,
};
export interface Cut {
  start: number;
  duration: number;
  focus: number;
  focus_kind: string;
  note: string;
}
export interface Match {
  track: { id: string };
  score: number;
  factors: { reason: string; points: number }[];
}
export interface Matches {
  cut: Cut;
  matches: Match[];
}
export interface Edit {
  id: string;
  sha256: string | null;
  original_sha256: string | null;
  clip_id: string;
  track_id: string | null;
  title: string | null;
  artist: string | null;
  source_url: string | null;
  sync: { method: string; start: number; accent: number | null; instructions: string };
  mode: Mode;
  platform: Platform;
  aspect: Aspect;
  settings: Settings;
  cut: Cut;
  created: string;
  duck: boolean;
  music_volume: number;
}
export interface Dashboard {
  preferences: Preferences;
  clips: Clip[];
  edits: Edit[];
  sources: Source[];
  refreshing: boolean;
  daily: boolean;
  immich: {
    configured: boolean;
    managed_address: string;
    address: string | null;
    environment: boolean;
    error: string | null;
    albums: { raw: string; edited: string; address: string } | null;
  };
  transfers: TransferSummary;
  ace: boolean;
}
export interface PhoneCheck {
  address: string;
  wifi_ping: "pong" | "denied" | "failed";
  detail: string;
  checked: string;
}
export interface Verification {
  filename: string;
  size_bytes: number;
  created: string;
  camera: string | null;
  sha256: string;
}
export interface Transfer {
  direction: "import" | "return";
  checksum: string | null;
  album_id: string;
  resource: string;
  name: string;
  job: Job;
  attempts: number;
  updated: string;
}
export interface TransferSummary {
  automatic: boolean;
  scanned: string | null;
  found: number | null;
  error: string | null;
  items: Transfer[];
}
export interface Job extends Stage {
  id: string;
  kind: "browser" | "inbox" | "import" | "return" | "render" | "music" | "legacy";
  status: "queued" | "running" | "done" | "error" | "cancelled";
  retryable: boolean;
  cancelable: boolean;
  attempt: number;
  results: string[];
}
export interface Stage {
  message: string;
  progress: number;
}
export type JobKind = "clip" | "export" | "ace" | "return" | "download" | "soundtrack";
export interface Videos {
  items: {
    id: string;
    checksum: string;
    originalFileName: string;
    fileCreatedAt: string;
    localDateTime: string | null;
    duration: string | number | null;
  }[];
  next: string | null;
  imported: string[];
}

export type Modal =
  | { kind: "track"; id: string; match?: Match }
  | { kind: "metadata" }
  | { kind: "preferences" }
  | { kind: "sources" }
  | { kind: "immich" }
  | { kind: "ace" };

export interface MusicActions {
  prefs: Preferences;
  inspect: (track: Track) => void;
  selected: string[];
  toggle: (track: Track) => void;
  favorite: (artist: string) => void;
  block: (track: Track) => void;
  importAudio: (link: string | null) => void;
  download: (track: Track) => void;
  downloadLossless: (track: Track) => void;
  modal: (modal: Modal) => void;
}
