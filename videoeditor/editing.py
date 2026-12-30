"""Plan sound offsets against a protected, real-time cut and render the picture once."""

import hashlib
import math
from bisect import bisect_left
from pathlib import Path
from typing import NamedTuple
from uuid import uuid4

from .catalog import catalog, track_by_id
from .footage import plan_cut
from .media import FFMPEG, LOCAL, audio_stream, probe, run, seconds, video_stream
from .models import (
    Aspect,
    AudioAnalysis,
    Choice,
    Clip,
    Cut,
    Edit,
    Mode,
    Platform,
    Problem,
    RenderRequest,
    Sync,
    Track,
)
from .pose import Progress
from .storage import database, get_audio, get_clip, now

PLATFORM_ACTION: dict[Platform, str] = {
    "Instagram Reels": "Create a Reel, select the video and tap Audio.",
    "TikTok": "Upload the video in TikTok and choose Add sound.",
    "YouTube Shorts": "Create a Short, select the video and choose Add sound.",
}
BEAT_TOLERANCE = 0.075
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
    music: Path | None
    sync: Sync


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
            raise Problem(f"Song cue must be at least {focus} to reach the video accent.")
        if track.duration is not None and start + cut.duration > track.duration + 0.001:
            raise Problem(
                f"The cue leaves too little of {track.title} for the full set. "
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
        raise Problem(
            f"{track.title} cannot cover this complete set from {timestamp(start)}. "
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


def prepare(root: Path, request: RenderRequest, cut: Cut) -> list[Version]:
    if request.mode == "local" and not request.permission:
        raise Problem("Confirm that you have permission to use the selected audio.")
    if len({c.track_id for c in request.choices}) != len(request.choices):
        raise Problem("Select each track once per batch.")
    versions: list[Version] = []
    tracks = catalog(root)
    for choice in request.choices:
        if choice.track_id is None:
            if request.mode != "social":
                raise Problem("Choose an available local song for a music export.")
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
            raise Problem(f"{track.title} is blocked. Restore it in preferences before using it.")
        path, audio = get_audio(root, track.id) if track.local else (None, None)
        sync = synchronize(cut, track, audio, choice, request.mode, request.platform)
        versions.append(Version(track, path, sync))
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
    if not stream or stream.codec_name != "h264" or abs(seconds(media, stream) - duration) > 0.15:
        raise Problem(f"Rendered video duration or codec failed validation for {path.name}.")
    audio = audio_stream(media)
    if bool(audio) != has_audio or (audio and audio.codec_name != "aac"):
        raise Problem(f"Rendered audio stream failed validation for {path.name}.")


def picture_path(root: Path, clip_id: str, cut: Cut, aspect: Aspect) -> Path:
    """Locate the original-sound cut shared by all mixes with the same picture."""
    identity = f"v{cut.picture_version}:{clip_id}:{cut.start}:{cut.duration}:{aspect}"
    key = hashlib.sha256(identity.encode()).hexdigest()
    return root / "exports" / f"{key}.mp4"


def picture(root: Path, path: Path, clip: Clip, cut: Cut, aspect: Aspect) -> Path:
    result = picture_path(root, clip.id, cut, aspect)
    if result.exists():
        verify_output(result, cut.duration, clip.analysis.has_audio)
        return result
    temp = root / "incoming" / f"{uuid4().hex}.mp4"
    try:
        run(
            [
                *FFMPEG,
                *LOCAL,
                "-ss",
                str(cut.start),
                "-i",
                str(path),
                "-t",
                str(cut.duration),
                "-map",
                "0:V:0",
                "-map",
                "0:a:0?",
                "-vf",
                video_filter(aspect),
                # A cut can start between frames. Rounding its timestamps to 1/fps loses frames.
                "-fps_mode:v",
                "passthrough",
                "-enc_time_base:v",
                "filter",
                "-c:v",
                "libx264",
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
            max(180, cut.duration * 8),
        )
        verify_output(temp, cut.duration, clip.analysis.has_audio)
        temp.replace(result)
    finally:
        temp.unlink(missing_ok=True)
    return result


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
            "-t",
            str(cut.duration),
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


def render_batch(root: Path, clip_id: str, request: RenderRequest, progress: Progress) -> list[str]:
    path, clip = get_clip(root, clip_id)
    cut = plan_cut(clip.analysis, request.settings)
    progress(0.04, "Choosing song offsets")
    versions = prepare(root, request, cut)
    progress(0.12, "Rendering the protected cut")
    clean = picture(root, path, clip, cut, request.aspect)
    results: list[Edit] = []
    temporary: list[Path] = []
    try:
        for index, version in enumerate(versions):
            progress(
                0.6 + index * 0.38 / len(versions),
                f"Preparing version {index + 1} of {len(versions)}",
            )
            edit_id = uuid4().hex
            track = version.track
            output = clean
            if request.mode == "local":
                if not version.music:
                    raise Problem("Cannot mix a recording without local audio.")
                output = root / "exports" / f"{edit_id}.mp4"
                temporary.append(output)
                mix(clean, version.music, output, cut, version.sync.start, clip, request)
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
                    filename=output.name,
                    settings=request.settings,
                    duck=request.mode == "local" and request.duck and clip.analysis.has_audio,
                    music_volume=request.music_volume if request.mode == "local" else 0,
                )
            )
        with database(root) as db:
            db.executemany(
                "INSERT INTO edits VALUES(?,?,?,?,?)",
                [(e.id, clip_id, e.track_id, e.model_dump_json(), e.created) for e in results],
            )
        temporary.clear()
    finally:
        for incomplete in temporary:
            incomplete.unlink(missing_ok=True)
    return [r.id for r in results]
