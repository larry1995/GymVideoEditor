"""Private, original-sound previews. Only a reviewed, source-bound recipe may shorten a clip."""

import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from shutil import disk_usage
from threading import Timer
from typing import Annotated, Literal, NamedTuple

from pydantic import Field, StringConstraints

from . import color
from .media import (
    FFMPEG,
    LOCAL,
    Probe,
    Stream,
    audio_stream,
    camera_input,
    camera_seconds,
    run,
    video_stream,
)
from .models import Problem, Record

type Label = Annotated[str, StringConstraints(pattern=r"^[\w @+./×·&'-]{0,45}$")]
type Preset = Literal["Cinematic-Powerlifting", "High-Energy-Gym-Edit", "Minimalist-Training-Log"]
PRESETS: tuple[Preset, ...] = (
    "Cinematic-Powerlifting",
    "High-Energy-Gym-Edit",
    "Minimalist-Training-Log",
)


class Shot(Record):
    clip: int = Field(ge=1)
    start: float = Field(ge=0)
    duration: float = Field(gt=0)
    title: Label
    detail: Label


class Recipe(Record):
    sources: tuple[str, ...]
    day: Label
    cuts: dict[Preset, tuple[Shot, ...]]


class Info(NamedTuple):
    video: Stream
    audio: Stream | None
    rotation: int
    source: Probe


def inspect(path: Path) -> Info:
    raw = run(
        [
            "ffprobe",
            "-v",
            "error",
            *LOCAL,
            "-format_whitelist",
            "mov",
            "-show_entries",
            "stream=index,codec_type,codec_name,width,height,duration,color_transfer,color_space,"
            "color_primaries,pix_fmt,start_time,has_b_frames,r_frame_rate,avg_frame_rate:"
            "stream_side_data=rotation:stream_disposition=default,attached_pic,timed_thumbnails:"
            "format=start_time,duration",
            "-of",
            "json",
            str(path),
        ],
        60,
    )
    source = Probe.model_validate_json(raw)
    primary = video_stream(source)
    if not primary or primary.codec_name not in ("h264", "hevc") or not primary.duration:
        raise Problem("Expected an AVC or HEVC camera track with known duration.")
    video = primary.model_copy(update={"duration": camera_seconds(path, source, primary)})
    rotation = next(
        (int(str(x["rotation"])) % 360 for x in video.side_data_list if "rotation" in x), 0
    )
    return Info(video, audio_stream(source), rotation, source)


def selection(folder: Path, paths: tuple[Path, ...], media: tuple[Info, ...]) -> Recipe:
    sources = tuple(p.stem for p in paths)
    file = folder / "recipe.json"
    if file.is_file():
        plan = Recipe.model_validate_json(file.read_bytes())
        if plan.sources != sources or set(plan.cuts) != set(PRESETS):
            raise Problem("Review this recipe against the current original files before rendering.")
        for shots in plan.cuts.values():
            last = 0
            end = 0.0
            if not shots:
                raise Problem("Every preview needs at least one complete lift.")
            for shot in shots:
                if (
                    shot.clip > len(paths)
                    or shot.clip < last
                    or (shot.clip == last and shot.start < end)
                ):
                    raise Problem("Invalid or out-of-order selection.")
                last, end = shot.clip, shot.start + shot.duration
                if end > (media[last - 1].video.duration or 0) + 0.001:
                    raise Problem("Selection extends outside its verified source.")
        return plan
    shots = tuple(
        Shot(
            clip=i,
            start=0,
            duration=m.video.duration or 0,
            title="Training",
            detail=f"Clip {i:02d}",
        )
        for i, m in enumerate(media, 1)
    )
    return Recipe(day="Training", sources=sources, cuts={p: shots for p in PRESETS})


def timestamp(value: float) -> str:
    cs = round(value * 100)
    return f"{cs // 360000}:{cs // 6000 % 60:02}:{cs // 100 % 60:02}.{cs % 100:02}"


def overlays(preset: Preset, recipe: Recipe) -> str:
    """Keep titles inside the phone safe area. Reject ASS control characters at the schema."""
    label, accent, font, size, y = {
        PRESETS[0]: ("POWERLIFTING", "95D7FA", "Georgia", 67, 1480),
        PRESETS[1]: ("HEAVY SESSION", "42F4D0", "Segoe UI Black", 72, 1460),
        PRESETS[2]: ("TRAINING LOG", "F3E7A5", "Segoe UI Semibold", 64, 1470),
    }[preset]
    events = [
        """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
ScaledBorderAndShadow: yes
WrapStyle: 2
[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Main,Segoe UI,44,&H00FFFFFF,&H00FFFFFF,&H90000000,&H90000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"""
    ]
    clock = 0.0
    shots = recipe.cuts[preset]
    total = sum(bool(shot.title) for shot in shots)
    chapter = 0
    for shot in shots:
        if shot.title:
            chapter += 1
            span = min(shot.duration, 6.0 if preset == PRESETS[2] else 4.3)
            fade = min(170, round(span * 200))
            prefix = f"Dialogue: 1,{timestamp(clock)},{timestamp(clock + span)},Main,,0,0,0,,"
            fx = rf"\fad({fade},{fade})"
            heading = f"{recipe.day.upper()}    /    {label}     {chapter:02d}   OF   {total:02d}"
            title = shot.title.upper() if preset == PRESETS[1] else shot.title
            lines = [
                (54, y - 30, r"\1c&H151311&\1a&H40&\p1", "m 0 0 l 965 0 965 242 0 242"),
                (54, y - 30, rf"\1c&H{accent}&\p1", "m 0 0 l 7 0 7 242 0 242"),
                (95, y, rf"\b700\fs30\fsp3\1c&H{accent}&", heading),
                (92, y + 41, rf"\fn{font}\fs{min(size, round(1410 / len(title)))}\b700", title),
                (95, y + 131, r"\fs42\b600\fsp1", shot.detail),
            ]
            for x, top, style, contents in lines:
                events.append(prefix + rf"{{\pos({x},{top}){fx}{style}}}" + contents)
        clock += shot.duration
    return "\n".join(events) + "\n"


def grade(preset: Preset) -> str:
    return {
        PRESETS[
            0
        ]: "eq=contrast=1.075:brightness=-0.037:saturation=0.88,colorbalance=bs=0.035:rh=0.035",
        PRESETS[1]: "eq=contrast=1.062:brightness=-0.012:saturation=1.12,unsharp=5:5:0.35",
        PRESETS[2]: "eq=contrast=1.02:brightness=-0.008:saturation=0.98",
    }[preset]


def video_filters(info: Info, frames: int) -> str:
    rotation = {0: "", 90: "transpose=cclock,", 180: "hflip,vflip,", 270: "transpose=clock,"}
    if info.rotation not in rotation:
        raise Problem("Unsupported camera orientation.")
    v = info.video
    filters = f"fps=30,{rotation[info.rotation]}"
    if v.color_transfer in color.HDR_TRANSFERS:
        filters += color.camera_filter(v, "libplacebo") + ","
    width, height = (v.height, v.width) if info.rotation % 180 else (v.width, v.height)
    if (width, height) != (1080, 1920):
        filters += (
            "scale=1080:1920:force_original_aspect_ratio=decrease:force_divisible_by=2,"
            "pad=1080:1920:(ow-iw)/2:(oh-ih)/2:color=0x111315,"
        )
    return (
        filters + "format=yuv420p,setsar=1,tpad=stop_mode=clone:stop_duration=0.1,"
        f"trim=end_frame={frames},settb=1/30,setpts=N"
    )


def validate(path: Path, length: float) -> None:
    v, a, rotation, _ = inspect(path)
    if (
        (v.codec_name, v.width, v.height, rotation) != ("h264", 1080, 1920, 0)
        or not a
        or a.codec_name != "aac"
    ):
        raise Problem("Preview failed the portrait H.264/AAC playback check.")
    if (
        not v.duration
        or not a.duration
        or a.start_time is None
        or v.start_time is None
        or max(
            abs(v.duration - length),
            abs(a.duration - length),
            abs(a.duration - v.duration),
            abs(a.start_time - v.start_time),
        )
        > 0.065
    ):
        raise Problem("Preview failed the audio/video timing check.")
    run(
        [
            *FFMPEG,
            "-threads",
            "3",
            *LOCAL,
            "-i",
            str(path),
            "-map",
            "0:v",
            "-map",
            "0:a",
            "-f",
            "null",
            "-",
        ],
        max(180, length * 5),
    )


def render(
    output: Path,
    paths: tuple[Path, ...],
    media: tuple[Info, ...],
    recipe: Recipe,
    preset: Preset,
    report: Callable[[str], None],
) -> Path:
    shots = recipe.cuts[preset]
    length = sum(shot.duration for shot in shots)
    if disk_usage(output).free < 512 * 1024**2 + length * 4_000_000:
        raise Problem("Free more local storage before rendering.")
    result = output / f"{preset}.mp4"
    draft = output / f"{preset}.partial.mp4"
    (output / "overlay.ass").write_text(overlays(preset, recipe), encoding="utf-8")
    cmd = [*FFMPEG, "-n", "-filter_complex_threads", "4"]
    filters: list[str] = []
    elapsed = 0.0
    for i, shot in enumerate(shots):
        # Rounding each duration independently would accumulate drift over multiple lifts.
        end = elapsed + shot.duration
        frames = round(end * 30) - round(elapsed * 30)
        samples = round(end * 48000) - round(elapsed * 48000)
        if frames < 1:
            raise Problem("A selected shot is shorter than one output frame. Extend the selection.")
        elapsed = end
        m = media[shot.clip - 1]
        cmd.extend(
            [
                "-noautorotate",
                f"-display_rotation:{m.video.index}",
                "0",
                "-threads",
                "3",
                *LOCAL,
                "-format_whitelist",
                "mov",
                "-t",
                str(shot.duration + 0.06),
                *camera_input(paths[shot.clip - 1], m.source, shot.start),
            ]
        )
        filters.append(f"[{i}:{m.video.index}]{video_filters(m, frames)}[v{i}]")
        sound = (
            f"[{i}:a:0]aresample=48000:async=1:first_pts=0"
            if m.audio
            else "anullsrc=r=48000:cl=stereo"
        )
        filters.append(
            f"{sound},aformat=sample_fmts=fltp:channel_layouts=stereo,apad,atrim=end_sample={samples},"
            f"asetpts=N/SR/TB,afade=t=in:d=0.025,afade=t=out:st={max(0, shot.duration - 0.04)}:d=0.04[a{i}]"
        )
    # A combined concat pads the sound of each shot to its last video frame.
    pictures = "".join(f"[v{i}]" for i in range(len(shots)))
    sounds = "".join(f"[a{i}]" for i in range(len(shots)))
    filters.append(f"{pictures}concat=n={len(shots)}:v=1:a=0,settb=1/30,setpts=N[raw]")
    filters.append(f"{sounds}concat=n={len(shots)}:v=0:a=1,asetpts=N/SR/TB[audio]")
    filters.append(f"[raw]{grade(preset)},ass=overlay.ass,format=yuv420p[out]")
    encoder = os.getenv("VIDEOEDITOR_GYM_ENCODER", "libx264")
    codecs = {
        "libx264": ["-preset", "veryfast", "-crf", "18", "-threads", "5"],
        "h264_nvenc": [
            "-preset",
            "p5",
            "-cq",
            "18",
            "-b:v",
            "0",
            "-maxrate",
            "20M",
            "-bufsize",
            "40M",
        ],
    }
    if encoder not in codecs:
        raise Problem("Use libx264 or h264_nvenc for gym previews.")
    cmd.extend(
        [
            "-filter_complex",
            ";".join(filters),
            "-map",
            "[out]",
            "-map",
            "[audio]",
            "-map_metadata",
            "-1",
            "-map_chapters",
            "-1",
            "-t",
            str(length),
            "-c:v",
            encoder,
            *codecs[encoder],
            "-colorspace",
            "bt709",
            "-color_trc",
            "bt709",
            "-color_primaries",
            "bt709",
            "-pix_fmt",
            "yuv420p",
            "-r",
            "30",
            "-g",
            "60",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-movflags",
            "+faststart",
            "-stats_period",
            "2",
            "-progress",
            "pipe:1",
            draft.name,
        ]
    )
    report(f"Rendering {preset}")
    with subprocess.Popen(
        cmd,
        cwd=output,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
    ) as process:
        if process.stdout is None:
            raise Problem("FFmpeg progress pipe unavailable.")
        deadline = Timer(max(300, length * 20), process.kill)
        deadline.start()
        try:
            for row in process.stdout:
                if row.startswith("out_time_us=") and row[12:].strip().isdigit():
                    report(f"Rendering {preset} {int(row[12:]) / 1e6:.1f} / {length:.1f} s")
            if process.wait(timeout=60):
                raise Problem("FFmpeg failed. Check encoder, HDR filter and available space.")
        finally:
            deadline.cancel()
            if process.poll() is None:
                process.terminate()
    report(f"Verifying {preset}")
    validate(draft, length)
    draft.replace(result)
    return result
