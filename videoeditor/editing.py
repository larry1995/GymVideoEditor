"""Plan sound offsets against a protected, real-time cut and render the picture once."""

import hashlib
import math
import os
import re
import sqlite3
import stat
from bisect import bisect_left
from collections.abc import Iterator
from contextlib import contextmanager
from fractions import Fraction
from io import BufferedReader
from pathlib import Path
from typing import NamedTuple
from uuid import uuid4

from . import color
from .catalog import AudioIdentity, LocalAudio, catalog_snapshot, track_by_id
from .footage import analyze_clip, current_analysis, plan_cut
from .library import refresh_analysis
from .media import (
    CAMERA_AVC,
    FFMPEG,
    LOCAL,
    InputFile,
    audio_stream,
    camera_input,
    camera_seconds,
    checked_digest,
    checked_media,
    open_readonly,
    probe,
    publish_upload,
    room_filter,
    run,
    staging_directory,
    video_stream,
)
from .models import (
    Aspect,
    AudioAnalysis,
    Choice,
    Clip,
    Credit,
    Cut,
    Edit,
    Key,
    Mode,
    MusicSource,
    Name,
    Platform,
    PublicProblem,
    Record,
    RenderRequest,
    Seconds,
    Sync,
    Track,
)
from .pose import Progress
from .storage import database, get_clip, now, save_clip

PLATFORM_ACTION: dict[Platform, str] = {
    "Instagram Reels": "Create a Reel, select the video and tap Audio.",
    "TikTok": "Upload the video in TikTok and choose Add sound.",
    "YouTube Shorts": "Create a Short, select the video and choose Add sound.",
}
BEAT_TOLERANCE = 0.075
RESELECT_AUDIO = (
    "The selected recording changed or cannot be verified. "
    "Choose the local song and confirm permission again."
)
# Keep the edit-list offset precise when the same H.264 stream is muxed a second time.
MP4_OUTPUT = (
    "-movie_timescale",
    "1000000",
    "-movflags",
    "+faststart",
    "-map_metadata",
    "-1",
    "-map_chapters",
    "-1",
)


class Version(NamedTuple):
    track: Track | None
    music: LocalAudio | None
    sync: Sync


class Rendered(NamedTuple):
    path: Path
    sha256: str


def render_path(folder: Path, filename: str) -> Path:
    """Allow only direct, unlinked render files under a canonical editor directory."""
    if (
        not re.fullmatch(r"[0-9a-f]{32}(?:[0-9a-f]{32})?\.mp4", filename)
        or folder.is_symlink()
        or folder.is_junction()
        or folder.resolve(strict=True) != folder
    ):
        raise PublicProblem(
            "Unsafe render location. Restore the local incoming and exports folders."
        )
    path = folder / filename
    if path.is_symlink() or path.is_junction():
        raise PublicProblem("Linked exports cannot be used. Render this cut again.")
    if path.exists():
        info = path.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or path.resolve(strict=True) != path
        ):
            raise PublicProblem("Expected a single regular export file. Render this cut again.")
    return path


def export_path(root: Path, filename: str) -> Path:
    return render_path(root.resolve() / "exports", filename)


@contextmanager
def staging_file(root: Path, filename: str) -> Iterator[Path]:
    """Keep the Windows staging directory in place while FFmpeg writes and publishes."""
    with staging_directory(root.resolve() / "incoming") as folder:
        temp = render_path(folder, filename)
        if temp.exists():
            raise PublicProblem("Staging file already exists. Retry the render.")
        try:
            yield temp
        finally:
            render_path(folder, filename).unlink(missing_ok=True)


def check_open_export(root: Path, path: Path, source: BufferedReader) -> None:
    info = os.fstat(source.fileno())
    current = export_path(root, path.name).lstat()
    if not os.path.samestat(info, current) or info.st_nlink != 1:
        raise PublicProblem("Export was exchanged. Render this cut again.")


@contextmanager
def verified_export(root: Path, filename: str, digest: str | None) -> Iterator[BufferedReader]:
    """Keep the verified handle open through delivery. Never trust hashes from legacy files."""
    if not digest:
        raise PublicProblem("This export predates verification. Render this cut again.")
    path = export_path(root, filename)
    if not path.is_file():
        raise PublicProblem("Export is missing. Render this cut again.")
    with open(str(path), "rb", opener=open_readonly) as source:
        check_open_export(root, path, source)
        if hashlib.file_digest(source, "sha256").hexdigest() != digest:
            raise PublicProblem(
                "Export bytes have changed. Restore the file or move it aside and render again."
            )
        check_open_export(root, path, source)
        source.seek(0)
        yield source


def publish_render(root: Path, temp: Path, filename: str) -> Rendered:
    """Persist the verified bytes and both names before a no-replace promotion."""
    folder = root.resolve() / "incoming"
    if temp != render_path(folder, temp.name):
        raise PublicProblem("Expected a local staged render. Render this cut again.")
    path = export_path(root, filename)
    if path.exists():
        raise PublicProblem("An export already occupies this name. Move it aside before retrying.")
    with checked_media(temp) as source:
        info = os.fstat(source.fileno())
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    with database(root) as db:
        db.execute(
            "INSERT INTO render_publications VALUES(?,?,?) ON CONFLICT(filename) "
            "DO UPDATE SET staged=excluded.staged,digest=excluded.digest",
            (filename, temp.name, digest),
        )
        db.execute("INSERT OR IGNORE INTO video_outputs VALUES(?)", (digest,))
    publish_upload(InputFile(digest, temp.name, temp, info), path)
    return Rendered(path, digest)


def resume_render(root: Path, filename: str) -> Rendered | None:
    """Recover the same staged or published file, never a name without a digest."""
    with database(root) as db:
        row = db.execute(
            "SELECT staged,digest FROM render_publications WHERE filename=?", (filename,)
        ).fetchone()
    if row is None:
        return None
    path = export_path(root, filename)
    digest = row["digest"]
    if not path.exists():
        with staging_directory(root.resolve() / "incoming") as folder:
            temp = render_path(folder, row["staged"])
            if not temp.exists():
                return None
            publish_upload(InputFile(digest, temp.name, temp, temp.lstat()), path)
    with verified_export(root, filename, digest):
        return Rendered(path, digest)


def timestamp(value: float) -> str:
    minutes, remainder = divmod(round(value, 2), 60)
    return f"{int(minutes):02d}:{remainder:05.2f}"


def nearest(grid: tuple[float, ...], time: float) -> float:
    """Find the closest event in a nonempty, ordered timeline."""
    i = bisect_left(grid, time)
    return min(grid[max(0, i - 1) : i + 1], key=lambda event: abs(event - time))


def audible_accents(times: tuple[float, ...], onsets: tuple[float, ...]) -> tuple[float, ...]:
    """Snap estimated beats to attacks. A tempo grid can continue through silence."""
    if not onsets:
        return ()
    confirmed: list[float] = []
    for time in times:
        attack = nearest(onsets, time)
        if abs(attack - time) <= BEAT_TOLERANCE:
            confirmed.append(attack)
    return tuple(confirmed)


def alignment(accents: tuple[float, ...], grid: tuple[float, ...], offset: float) -> float:
    if not grid or not accents:
        return 0.0
    score = 0.0
    for moment in accents:
        time = moment + offset
        distance = nearest(grid, time) - time
        score += math.exp(-0.5 * (distance / BEAT_TOLERANCE) ** 2)
    return score / len(accents)


def choose_accent(audio: AudioAnalysis, cut: Cut) -> tuple[float, str]:
    """Center one musical accent exactly. Prefer drops, then optimize secondary rep/beat matches."""
    latest = audio.duration - cut.duration
    beats = audible_accents(audio.beats, audio.onsets)
    grid = beats or audio.onsets
    candidates: list[tuple[float, float, str]] = []
    for times, weight, kind in [
        (audio.drops, 1.0, "Estimated drop"),
        (audible_accents(audio.choruses, audio.onsets), 0.60, "Hook candidate"),
        (audible_accents(audio.downbeats, audio.onsets), 0.65, "Estimated downbeat"),
        (beats, 0.48, "Detected beat"),
        (audio.onsets, 0.28, "Detected onset"),
    ]:
        for accent in times:
            start = accent - cut.focus
            if not 0 <= start <= latest:
                continue
            level = audio.energy_curve[
                min(len(audio.energy_curve) - 1, int(accent / audio.curve_interval))
            ]
            score = weight + 0.32 * alignment(cut.accents, grid, start) + 0.12 * level
            candidates.append((score, -start, kind))
    if candidates:
        _, negative_start, kind = max(candidates)
        return round(-negative_start, 4), kind
    viable = [s for s in audio.segments if s.start <= latest and s.length >= cut.duration]
    return (min(viable, key=lambda s: s.length).start if viable else 0.0), "No reliable accent"


def synchronize(
    cut: Cut,
    track: Track,
    audio: AudioAnalysis | None,
    choice: Choice,
    mode: Mode,
    platform: Platform,
) -> Sync:
    # Omitting the cue uses the saved tag. Clearing it explicitly requests automatic timing.
    cue = choice.cue if "cue" in choice.model_fields_set else track.cue
    focus = timestamp(cut.focus)
    if cue is not None:
        start = round(cue - cut.focus, 4)
        if start < 0:
            raise PublicProblem(f"Song cue must be at least {focus} to reach the video accent.")
        if track.duration is not None and start + cut.duration > track.duration + 0.001:
            raise PublicProblem(
                "The cue leaves too little of this track for the full set. "
                "Choose an earlier accent or clear the cue for automatic timing."
            )
        accent: float | None = cue
        method = "Supplied song cue"
    elif audio and audio.duration >= cut.duration:
        start, method = choose_accent(audio, cut)
        accent = round(start + cut.focus, 4) if method != "No reliable accent" else None
    else:
        start, accent, method = 0.0, None, "Unverified timing"
    if mode == "local" and (not audio or start + cut.duration > audio.duration + 0.001):
        raise PublicProblem(
            "This recording cannot cover the entire set from the selected cue. "
            "Pick a longer local track or use social export."
        )
    timing = (
        f"Place the song accent at {timestamp(accent)} on {cut.focus_kind.lower()} at {focus} in the video."
        if accent is not None
        else f"Timing is unverified. Slide the sound by ear until a strong beat lands on "
        f"{cut.focus_kind.lower()} at {focus} in the video."
    )
    song = f"{track.title} — {track.artist}" if track.artist else track.title
    if mode == "social":
        instructions = (
            f"{PLATFORM_ACTION[platform]} Search for {song}. Confirm the version and availability in your region. "
            f"Suggested song start {timestamp(start)}. {timing} Keep any original gym audio audible. "
            "This file contains no added music."
        )
        if track.duration is not None and track.duration < cut.duration:
            instructions += " The listed recording is shorter than the video. Use a longer version or leave the remaining gym sound unaccompanied."
    else:
        instructions = f"{song}. Music starts at {timestamp(start)}. {timing}"
        if track.origin:
            source = track.origin
            instructions += f"\n\n{source.credit}\n{source.notice}\n{source.terms}"
    return Sync(start=start, accent=accent, method=method, instructions=instructions)


class RenderCredit(Record):
    """Only the catalog fields that can change a published mix or its attribution."""

    id: Key
    title: Name
    artist: Name | None
    duration: Seconds | None
    origin: MusicSource | None
    sources: tuple[Credit, ...]
    recording: AudioIdentity | None = None


class QueuedRender(RenderRequest):
    # Jobs written before attribution snapshots have only the original request.
    credits: tuple[RenderCredit, ...] = ()


def freeze_render(root: Path, request: RenderRequest) -> QueuedRender:
    """Capture the selected credits and omitted cues. An explicit null means automatic timing."""
    choices = list(request.choices)
    credits: list[RenderCredit] = []
    tracks, recordings = (
        catalog_snapshot(root) if any(item.track_id for item in choices) else ([], {})
    )
    for index, item in enumerate(request.choices):
        if item.track_id is None:
            continue
        track = track_by_id(tracks, item.track_id)
        credit = RenderCredit.model_validate(track, from_attributes=True)
        if music := recordings.get(item.track_id):
            credit = credit.model_copy(update={"recording": music.identity})
        credits.append(credit)
        if "cue" not in item.model_fields_set:
            choices[index] = item.model_copy(update={"cue": track.cue})
    return QueuedRender(
        **request.model_dump(exclude={"choices"}), choices=tuple(choices), credits=tuple(credits)
    )


def current_tracks(
    root: Path, choices: tuple[Choice, ...]
) -> tuple[list[Track], dict[str, LocalAudio]]:
    """Refresh just the selected recordings before choosing a cue or reading current permissions."""
    tracks, recordings = catalog_snapshot(root)
    earlier = {
        track.id for track in tracks if track.analysis_state == "earlier" and not track.blocked
    }
    chosen = [c.track_id for c in choices if c.track_id in earlier]
    if not chosen:
        return tracks, recordings
    for key in chosen:
        refresh_analysis(root, key)
    return catalog_snapshot(root)


def prepare(root: Path, request: QueuedRender, cut: Cut) -> list[Version]:
    if request.mode == "local" and not request.permission:
        raise PublicProblem("Confirm that you have permission to use the selected audio.")
    if len({c.track_id for c in request.choices}) != len(request.choices):
        raise PublicProblem("Select each track once per batch.")
    versions: list[Version] = []
    tracks, recordings = (
        current_tracks(root, request.choices)
        if any(c.track_id for c in request.choices)
        else ([], {})
    )
    for choice in request.choices:
        if choice.track_id is None:
            if request.mode != "social":
                raise PublicProblem("Choose an available local song for a music export.")
            versions.append(
                Version(
                    None,
                    None,
                    Sync(
                        start=0,
                        accent=None,
                        method="Original sound",
                        instructions=f"{PLATFORM_ACTION[request.platform]} Add music if desired. "
                        f"The video accent is at {timestamp(cut.focus)}. No music was added.",
                    ),
                )
            )
            continue
        track = track_by_id(tracks, choice.track_id)
        if track.blocked:
            raise PublicProblem("This track is blocked. Restore it in preferences before using it.")
        if track.analysis_state == "earlier":
            raise PublicProblem("The recording changed during analysis. Rescan the library.")
        music = recordings.get(track.id)
        credit = next((entry for entry in request.credits if entry.id == track.id), None)
        # A catalog ID can be reassigned. Earlier jobs cannot prove which bytes were authorized.
        if not music or not credit or music.identity != credit.recording:
            if request.mode == "local":
                raise PublicProblem(RESELECT_AUDIO)
            music = None
        if request.credits and not credit:
            raise PublicProblem("The queued song credit is missing. Create a new render.")
        if credit:
            track = track.model_copy(
                update={key: value for key, value in credit if key != "recording"}
            )
        audio = music.analysis if music else None
        sync = synchronize(cut, track, audio, choice, request.mode, request.platform)
        versions.append(Version(track, music, sync))
    return versions


def video_filter(aspect: Aspect) -> str:
    if aspect == "source":
        return "pad=ceil(iw/2)*2:ceil(ih/2)*2"
    return (
        "split=2[back][front];"
        "[back]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,"
        "gblur=sigma=15,eq=brightness=-0.25,scale=1080:1920,setsar=1[bg];"
        "[front]scale=1080:1920:force_original_aspect_ratio=decrease:"
        "force_divisible_by=2,setsar=1[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2"
    )


def verify_output(path: Path, duration: float, has_audio: bool) -> None:
    media = probe(path)
    stream = video_stream(media)
    if (
        not stream
        or stream.codec_name != "h264"
        or abs(camera_seconds(path, media, stream) - duration) > 0.15
    ):
        raise PublicProblem("Rendered video duration or codec failed validation.")
    audio = audio_stream(media)
    if bool(audio) != has_audio or (audio and audio.codec_name != "aac"):
        raise PublicProblem("Rendered audio stream failed validation.")


def picture_path(root: Path, clip_id: str, cut: Cut, aspect: Aspect) -> Path:
    """Locate the original-sound cut shared by all mixes with the same picture."""
    identity = f"v{cut.picture_version}:{clip_id}:{cut.start}:{cut.duration}:{aspect}"
    key = hashlib.sha256(identity.encode()).hexdigest()
    return root / "exports" / f"{key}.mp4"


def picture(root: Path, path: Path, clip: Clip, cut: Cut, aspect: Aspect) -> Path:
    return render_picture(root, path, clip, cut, aspect).path


def render_picture(root: Path, path: Path, clip: Clip, cut: Cut, aspect: Aspect) -> Rendered:
    result = export_path(root, picture_path(root, clip.id, cut, aspect).name)
    restored = resume_render(root, result.name)
    if restored:
        return restored
    if result.exists():
        with database(root) as db:
            rows = db.execute(
                "SELECT record FROM edits WHERE clip_id=? ORDER BY rowid DESC", (clip.id,)
            )
            for row in rows:
                prior = Edit.model_validate_json(row[0])
                if (
                    prior.original_sha256
                    and picture_path(root, clip.id, prior.cut, prior.aspect).name == result.name
                ):
                    with verified_export(root, result.name, prior.original_sha256):
                        return Rendered(result, prior.original_sha256)
        raise PublicProblem("Unverified picture at this location. Move it aside before retrying.")
    info = probe(path)
    video = video_stream(info)
    if video is None:
        raise PublicProblem("The original video stream is missing. Check the source file.")
    grade = color.camera_filter(video, "cpu")
    budget = max(180.0, cut.duration * 8)
    if aspect == "source" and video.color_transfer in color.HDR_TRANSFERS:
        # Full-resolution 4K HDR conversion can drop below 15 fps at camera rates of 120 fps.
        rates = [
            float(Fraction(rate))
            for rate in (video.avg_frame_rate, video.r_frame_rate)
            if re.fullmatch(r"[1-9]\d*/[1-9]\d*", rate)
        ]
        fps = (
            (video.nb_frames / clip.analysis.duration)
            if video.nb_frames
            else next(iter(rates), 120.0)
        )
        budget = max(budget, cut.duration * min(240.0, fps) / 6)
    if aspect == "portrait" and video.color_transfer in color.HDR_TRANSFERS:
        # Bound the linear RGB surfaces to the largest visible layer before tone mapping.
        grade = (
            "scale=w='min(iw,1080)':h='min(ih,1920)':force_original_aspect_ratio=decrease:"
            "force_divisible_by=2:flags=lanczos,setsar=1," + grade
        )
    # Keep the actual end of the recording even when an older analysis undercounts VFR frames.
    limit = (
        ()
        if cut.start + cut.duration >= clip.analysis.duration - 0.0001
        else ("-t", str(cut.duration))
    )
    with staging_file(root, f"{uuid4().hex}.mp4") as temp:
        run(
            [
                *FFMPEG,
                *LOCAL,
                *camera_input(path, info, cut.start),
                *limit,
                "-map",
                f"0:{video.index}",
                "-map",
                "0:a:0?",
                "-vf",
                grade + "," + video_filter(aspect),
                *(["-af", room_filter(cut.duration, 48000)] if clip.analysis.has_audio else []),
                # A cut can start between frames. Rounding its timestamps to 1/fps loses frames.
                *CAMERA_AVC,
                "-crf",
                "18",
                "-preset",
                "veryfast",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-ar",
                "48000",
                "-ac",
                "2",
                *MP4_OUTPUT,
                str(temp),
            ],
            budget,
        )
        verify_output(temp, cut.duration, clip.analysis.has_audio)
        return publish_render(root, temp, result.name)


def mix_filter(has_audio: bool, cut: Cut, start: float, request: RenderRequest) -> str:
    # Cues use decoded song time, independent of a container offset or MP3 encoder delay.
    music = (
        f"[1:a:0]asetpts=PTS-STARTPTS,atrim=start={start}:duration={cut.duration},"
        "asetpts=PTS-STARTPTS,"
        "aformat=sample_rates=48000:channel_layouts=stereo,"
        f"volume={request.music_volume},afade=t=in:d=0.07,"
        f"afade=t=out:st={max(0, cut.duration - 0.35)}:d=0.35"
    )
    limit = "alimiter=limit=0.96:level=0:latency=1[out]"
    if not has_audio:
        return f"{music},{limit}"
    # Ducking can end the music between packets. Let the bounded room track set the length.
    gym = (
        "[0:a:0]aformat=sample_rates=48000:channel_layouts=stereo,"
        f"apad,atrim=duration={cut.duration}"
    )
    if request.duck:
        mix = (
            f"{music}[song];{gym},asplit=2[room][key];"
            "[song][key]sidechaincompress=threshold=0.085:ratio=10:attack=4:"
            "release=300:detection=peak[bed];[room][bed]"
        )
    else:
        mix = f"{music}[bed];{gym}[room];[room][bed]"
    return mix + "amix=inputs=2:duration=first:normalize=0," + limit


def mix(
    source: Path,
    music: Path,
    output: Path,
    cut: Cut,
    start: float,
    clip: Clip,
    request: RenderRequest,
) -> None:
    filters = mix_filter(clip.analysis.has_audio, cut, start, request)
    run(
        [
            *FFMPEG,
            # A silent source can start a fraction of a frame after the cut boundary.
            "-copyts",
            *LOCAL,
            "-i",
            str(source),
            *LOCAL,
            "-i",
            str(music),
            "-filter_complex",
            filters,
            "-map",
            "0:v:0",
            "-map",
            "[out]",
            # The picture is already cut. Only the audio filter should bound the soundtrack.
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-b:a",
            "224k",
            *MP4_OUTPUT,
            str(output),
        ],
        max(120, cut.duration * 2),
    )
    verify_output(output, cut.duration, True)


def render_source(root: Path, clip_id: str, progress: Progress) -> tuple[Path, Clip]:
    """Refresh a legacy proxy and its clock once, before choosing any music or cut duration."""
    path, clip = get_clip(root, clip_id)
    if current_analysis(clip):
        return path, clip
    if path.parent != root / "video":
        raise PublicProblem("Check the original in the editor's working folder.")
    with checked_media(path) as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != clip.id:
            raise PublicProblem("The working copy changed. Restore the verified original first.")
        fresh = analyze_clip(root, path, clip.id, clip.name, lambda v, msg: progress(v * 0.04, msg))
        updated = clip.model_copy(update={"analysis": fresh.analysis})
        save_clip(root, updated, path)
    return path, updated


def insert_batch(db: sqlite3.Connection, results: list[Edit]) -> list[str]:
    db.executemany(
        "INSERT INTO edits VALUES(?,?,?,?,?)",
        [(e.id, e.clip_id, e.track_id, e.model_dump_json(), e.created) for e in results],
    )
    return [e.id for e in results]


def render_batch(root: Path, clip_id: str, request: RenderRequest, progress: Progress) -> list[str]:
    """Direct, unqueued rendering for local callers."""
    results = prepared_batch(root, uuid4().hex, clip_id, freeze_render(root, request), progress)
    with database(root) as db:
        return insert_batch(db, results)


def prepared_batch(
    root: Path, job_id: str, clip_id: str, request: QueuedRender, progress: Progress
) -> list[Edit]:
    """Keep verified parts private until their owner commits all edit IDs."""
    path, clip = render_source(root, clip_id, progress)
    cut = plan_cut(clip.analysis, request.settings)
    progress(0.04, "Choosing song offsets")
    versions = prepare(root, request, cut)
    progress(0.12, "Rendering the protected cut")
    clean = render_picture(root, path, clip, cut, request.aspect)
    results: list[Edit] = []
    recipe = request.model_dump_json(exclude={"credits"})
    for index, version in enumerate(versions):
        progress(
            0.6 + index * 0.38 / len(versions),
            f"Preparing version {index + 1} of {len(versions)}",
        )
        # The durable job and exact picture, timing and mix recipe identify this version.
        key = f"{job_id}:{index}:{clean.sha256}:{version.sync.model_dump_json()}:{recipe}"
        edit_id = hashlib.sha256(key.encode()).hexdigest()[:32]
        track = version.track
        output = clean
        if request.mode == "local":
            music = version.music
            if not music:
                raise PublicProblem("Cannot mix a recording without local audio.")
            filename = f"{edit_id}.mp4"
            restored = resume_render(root, filename)
            if restored:
                output = restored
            else:
                with staging_file(root, f"{uuid4().hex}.mp4") as temp:
                    with (
                        verified_export(root, clean.path.name, clean.sha256),
                        checked_media(music.path) as source,
                    ):
                        if checked_digest(music.path, source) != music.identity.rendition:
                            raise PublicProblem(RESELECT_AUDIO)
                        mix(clean.path, music.path, temp, cut, version.sync.start, clip, request)
                    output = publish_render(root, temp, filename)
        source_url = next((c.url for c in track.sources if c.url), None) if track else None
        if track and track.origin and request.mode == "local":
            source_url = track.origin.url
        results.append(
            Edit(
                id=edit_id,
                clip_id=clip_id,
                track_id=track.id if track else None,
                title=track.title if track else None,
                artist=track.artist if track else None,
                source_url=source_url,
                mode=request.mode,
                platform=request.platform,
                aspect=request.aspect,
                cut=cut,
                sync=version.sync,
                created=now(),
                filename=output.path.name,
                sha256=output.sha256,
                original_sha256=clean.sha256,
                settings=request.settings,
                duck=request.mode == "local" and request.duck and clip.analysis.has_audio,
                music_volume=request.music_volume if request.mode == "local" else 0,
            )
        )
    progress(1, "Saving completed renders")
    return results
