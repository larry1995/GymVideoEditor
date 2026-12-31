"""Typed, immutable records shared between the HTTP, SQLite and media boundaries."""

from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    StringConstraints,
    ValidationInfo,
    field_validator,
)


class Record(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, allow_inf_nan=False, str_strip_whitespace=True
    )


type Key = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32,64}$")]
type Sha256 = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
type Name = Annotated[str, StringConstraints(min_length=1, max_length=400)]
type Level = Annotated[float, Field(ge=0, le=1)]
type Seconds = Annotated[float, Field(ge=0)]
type Exercise = Literal["Squat", "Bench press", "Deadlift", "Overhead press", "General training"]
type Platform = Literal["Instagram Reels", "TikTok", "YouTube Shorts"]
type Genre = Literal[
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
]
type Mode = Literal["social", "local"]
type Aspect = Literal["source", "portrait"]


class Preferences(Record):
    artists: tuple[Name, ...] = Field(max_length=100)
    genres: tuple[Genre, ...]
    blocked: tuple[Key, ...]
    popularity_weight: Level


class Song(Record):
    """Only values supplied by a metadata source or the file owner belong here."""

    title: Name
    artist: Name | None = None
    genres: tuple[Name, ...] = ()
    release_date: str | None = None
    language: Name | None = None
    bpm: float | None = Field(default=None, gt=0, le=400)
    energy: Level | None = None
    duration: Seconds | None = None
    cue: Seconds | None = None
    artwork: HttpUrl | None = None


class Listing(Record):
    platform: Name
    url: HttpUrl | None
    rank: int | None = Field(default=None, ge=1)
    popularity: float | None = Field(default=None, ge=0, le=100)
    as_of: str | None = None


class Entry(Record):
    song: Song
    listing: Listing


class Source(Record):
    id: str
    label: str
    url: HttpUrl
    interval_hours: int | None
    note: str
    enabled: bool


class SourceStatus(Source):
    refreshed: str | None
    error: str | None
    count: int


class Credit(Listing):
    source: str
    updated: str


class Segment(Record):
    start: Seconds
    length: Seconds
    score: Level


class AudioAnalysis(Record):
    duration: Seconds
    bpm: float | None
    energy: Level
    energy_curve: tuple[float, ...]
    curve_interval: float
    onsets: tuple[float, ...]
    beats: tuple[float, ...]
    downbeats: tuple[float, ...]
    drops: tuple[float, ...]
    choruses: tuple[float, ...]
    segments: tuple[Segment, ...]


class MusicSource(Record):
    """Public release page, terms and credit for a specific recording."""

    url: HttpUrl
    terms: HttpUrl
    notice: str
    credit: str


class LosslessOption(Record):
    format: Literal["WAV", "FLAC"]
    size_bytes: int = Field(gt=0, le=100 * 1024 * 1024)
    local: bool


class Track(Song):
    id: Key
    sources: tuple[Credit, ...]
    local: bool
    local_name: str | None
    download: MusicSource | None
    origin: MusicSource | None
    category: str | None
    updated: str
    blocked: bool
    uses: int
    analysis_summary: str | None
    ai_music: bool = False
    album: str | None = None
    library_format: str | None = None
    needs_scan: bool = False
    lossless: LosslessOption | None = None
    local_cover: str | None = None


class Rep(Record):
    start: Seconds
    effort: Seconds
    lockout: Seconds
    end: Seconds


class Footage(Record):
    duration: Seconds
    width: int
    height: int
    has_audio: bool
    exercise: Exercise
    pose_coverage: Level
    reps: tuple[Rep, ...]
    speed: Level
    intensity: Level
    atmosphere: str
    motion: tuple[float, ...]
    impacts: tuple[float, ...]
    focus: Seconds
    focus_kind: str
    protected_start: Seconds
    protected_end: Seconds
    note: str
    # Earlier analyses located one set without inspecting the remaining footage for other lifts.
    trim_basis: Literal["pose", "pose_and_motion"] = "pose"
    # Reports saved before frame-relative sound and VFR tail checks have no version.
    analysis_version: int = Field(default=1, ge=1)


class Clip(Record):
    id: Key
    name: Name
    created: str
    analysis: Footage


class CutSettings(Record):
    target: int | None = Field(default=None, ge=15, le=90)
    exercise: Exercise | None = None
    intensity: Level | None = None
    focus: Seconds | None = None
    keep_start: Seconds | None = None
    keep_end: Seconds | None = None


class Cut(Record):
    start: Seconds
    duration: Seconds
    focus: Seconds
    focus_kind: str
    accents: tuple[float, ...]
    note: str
    # Existing edits must still resolve their original-sound picture after renderer changes.
    picture_version: Literal[1, 2, 3, 4, 5, 6] = 1


class Factor(Record):
    reason: str
    points: float


class Match(Record):
    track: Track
    score: float
    factors: tuple[Factor, ...]


class MatchRequest(Record):
    settings: CutSettings
    pool: Literal["all", "local", "trending", "downloads"]
    exclude: tuple[Key, ...] = ()


class MatchResult(Record):
    matches: tuple[Match, ...]
    cut: Cut


class Choice(Record):
    track_id: Key | None
    cue: Seconds | None = None


class RenderRequest(Record):
    settings: CutSettings
    mode: Mode
    platform: Platform
    aspect: Aspect
    choices: tuple[Choice, ...] = Field(min_length=1, max_length=5)
    permission: bool = False
    music_volume: Level = 0.65
    duck: bool = True


class Sync(Record):
    start: Seconds
    accent: Seconds | None
    method: str
    instructions: str


class Edit(Record):
    """Render-time hashes of the deliverable and its gym-sound picture. Null means unverified."""

    id: Key
    clip_id: Key
    track_id: Key | None
    title: str | None
    artist: str | None
    source_url: HttpUrl | None
    mode: Mode
    platform: Platform
    aspect: Aspect
    cut: Cut
    sync: Sync
    created: str
    filename: str
    settings: CutSettings
    duck: bool
    music_volume: Level
    sha256: Sha256 | None = None
    original_sha256: Sha256 | None = None


class Job(Record):
    id: Key
    status: Literal["queued", "running", "done", "error"]
    progress: Level
    message: str
    results: tuple[str, ...] = ()

    @field_validator("message")
    @classmethod
    def safe_history(cls, value: str, info: ValidationInfo) -> str:
        """Old failure messages were stored as 'ExceptionType: raw exception'."""
        if info.data.get("status") == "error" and ": " in value:
            return "Previous attempt failed. Check settings and retry."
        return value


class Problem(ValueError):
    """An input, processing or provider error which may contain private details."""


class PublicProblem(Problem):
    """An actionable diagnostic with no private identifiers, paths or remote text."""


class Missing(LookupError):
    """A requested local record or media file is unavailable."""
