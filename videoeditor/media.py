"""Use FFmpeg for local, unencrypted files only. All decoder arguments are explicit."""

import ctypes
import hashlib
import logging
import math
import os
import shutil
import stat
import struct
import subprocess
import sys
from collections.abc import Callable, Iterable, Iterator
from contextlib import AbstractContextManager, contextmanager
from contextvars import ContextVar
from io import BufferedReader
from pathlib import Path
from typing import NamedTuple
from uuid import uuid4

import numpy as np
import numpy.typing as npt
from pydantic import BaseModel, Field

from . import shared
from .models import Problem, PublicProblem

if sys.platform == "win32":
    import _winapi
    import msvcrt

logger = logging.getLogger(__name__)


type Signal = npt.NDArray[np.float32]
type Curve = npt.NDArray[np.float64]
FFMPEG = ("ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-xerror")
LOCAL = ("-protocol_whitelist", "file,pipe")
RATE = 16000
# Keep the advertised MP4 duration aligned with the last frame even after a long VFR hold.
CAMERA_AVC = (
    "-fps_mode:v",
    "passthrough",
    "-enc_time_base:v",
    "filter",
    "-c:v",
    "libx264",
    "-bf:v",
    "0",
)


class Stream(BaseModel):
    index: int = Field(ge=0)
    codec_type: str
    codec_name: str | None = None
    has_b_frames: int = 0
    nb_frames: int | None = None
    r_frame_rate: str = ""
    avg_frame_rate: str = ""
    color_transfer: str | None = None
    color_primaries: str | None = None
    color_space: str | None = None
    pix_fmt: str | None = None
    start_time: float | None = None
    width: int = 0
    height: int = 0
    tags: dict[str, str] = Field(default_factory=dict)
    disposition: dict[str, int] = Field(default_factory=dict)
    side_data_list: list[dict[str, object]] = Field(default_factory=list)
    duration: float | None = None


class Container(BaseModel):
    duration: float | None = None
    start_time: float | None = None
    tags: dict[str, str] = Field(default_factory=dict)


class Probe(BaseModel):
    streams: list[Stream]
    format: Container


class InputFile(NamedTuple):
    digest: str
    name: str
    temp: Path
    identity: os.stat_result


_decoding: ContextVar[BufferedReader] = ContextVar("decoding_upload")


def check_tools() -> None:
    for name in ("ffmpeg", "ffprobe"):
        if not shutil.which(name):
            raise Problem(f"Install FFmpeg with {name} on PATH before starting VideoEditor.")
    if b"chromaprint" not in run(["ffmpeg", "-hide_banner", "-muxers"], 20):
        raise Problem("Use an FFmpeg build with the Chromaprint muxer for audio deduplication.")


def run(args: list[str], timeout: float) -> bytes:
    try:
        result = subprocess.run(args, capture_output=True, timeout=timeout, check=True)
        return result.stdout
    except subprocess.CalledProcessError as exc:
        tool = "FFprobe" if args[0] == "ffprobe" else "FFmpeg"
        raise PublicProblem(
            f"{tool} failed (exit {exc.returncode}). Check the file is complete and the codec is supported."
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise PublicProblem(
            f"Media processing timed out after {timeout:g} seconds. Check the file and retry."
        ) from exc


if sys.platform == "win32":

    def _windows_reader(name: str, access: int) -> int:
        # FILE_SHARE_READ and FILE_FLAG_OPEN_REPARSE_POINT apply to the actual handle.
        handle = _winapi.CreateFile(name, access, 1, 0, _winapi.OPEN_EXISTING, 0x00200000, 0)
        try:
            return msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
        except OSError:
            _winapi.CloseHandle(handle)
            raise


def open_readonly(name: str, flags: int) -> int:
    """Hold a Windows read share only, denying writes and renames through the transfer."""
    if sys.platform == "win32":
        return _windows_reader(name, _winapi.GENERIC_READ)
    return os.open(name, flags | os.O_NOFOLLOW)


def _open_for_move(name: str, flags: int) -> int:
    if sys.platform == "win32":
        # DELETE authorizes a rename by this handle. Sharing still permits reads only.
        return _windows_reader(name, _winapi.GENERIC_READ | 0x10000)
    return open_readonly(name, flags)


@contextmanager
def staging_directory(directory: Path) -> Iterator[Path]:
    """Pin the directory itself before validation and until the final write or cleanup."""
    folder = directory.absolute()
    handle = None
    if sys.platform == "win32":
        # A metadata-only handle does not participate in Windows delete sharing checks.
        handle = _winapi.CreateFile(
            str(folder), _winapi.GENERIC_READ, 3, 0, _winapi.OPEN_EXISTING, 0x02200000, 0
        )
    try:
        if folder.is_junction() or folder.is_symlink() or folder.resolve(strict=True) != folder:
            raise PublicProblem(
                "Unsafe render or upload location. Check the staging and output folders."
            )
        yield folder
    finally:
        if sys.platform == "win32" and handle is not None:
            _winapi.CloseHandle(handle)


def checked_media(path: Path) -> AbstractContextManager[BufferedReader]:
    return _checked_media(path, open_readonly)


def _check_identity(path: Path, source: BufferedReader) -> None:
    info = os.fstat(source.fileno())
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or not os.path.samestat(info, path.lstat())
    ):
        raise PublicProblem("Media file linked or exchanged. Restore it and retry.")


@contextmanager
def _checked_media(path: Path, opener: Callable[[str, int], int]) -> Iterator[BufferedReader]:
    """Open the canonical, unlinked file while its parent cannot be exchanged."""
    with staging_directory(path.parent):
        if path.is_junction() or path.is_symlink() or path.resolve() != path or not path.is_file():
            raise PublicProblem("Restore the local media file and retry.")
        with open(str(path), "rb", opener=opener) as source:
            _check_identity(path, source)
            yield source


def encode_preview(root: Path, name: str, arguments: list[str], timeout: float) -> Path:
    with staged_preview(root, name, arguments, timeout):
        return root / "previews" / name


@contextmanager
def staged_preview(root: Path, name: str, arguments: list[str], timeout: float) -> Iterator[Path]:
    """Stage both preview formats privately so FFmpeg never truncates an existing link."""
    with (
        staging_directory(root / "incoming") as incoming,
        staging_directory(root / "previews") as previews,
    ):
        output = shared.below(previews, name)
        temp = incoming / f"{uuid4().hex}{output.suffix}"
        try:
            run([*FFMPEG, *LOCAL, *arguments, str(temp)], timeout)
            yield temp
            temp.replace(output)
        finally:
            temp.unlink(missing_ok=True)


def verified_upload(upload: InputFile) -> AbstractContextManager[BufferedReader]:
    return _verified_upload(upload, open_readonly)


@contextmanager
def _verified_upload(
    upload: InputFile, opener: Callable[[str, int], int]
) -> Iterator[BufferedReader]:
    """Bind processing to the original file object and bytes received during staging."""
    with _checked_media(upload.temp, opener) as source:
        if (
            not os.path.samestat(os.fstat(source.fileno()), upload.identity)
            or hashlib.file_digest(source, "sha256").hexdigest() != upload.digest
        ):
            raise PublicProblem("Staged upload changed. Import the original file again.")
        _check_identity(upload.temp, source)
        source.seek(0)
        yield source


def checked_digest(path: Path, source: BufferedReader) -> str:
    """Hash the open media, recheck its identity and link count, then rewind for delivery."""
    digest = hashlib.file_digest(source, "sha256").hexdigest()
    _check_identity(path, source)
    source.seek(0)
    return digest


def file_revision(source: BufferedReader) -> tuple[int, int, int, int, int]:
    """Use the change time, even on Windows where stat's ctime is the creation time."""
    info = os.fstat(source.fileno())
    changed = info.st_ctime_ns
    if sys.platform == "win32":
        # FILE_BASIC_INFO holds four timestamps followed by attributes and padding.
        basic = (ctypes.c_int64 * 5)()
        query = ctypes.WinDLL("kernel32", use_last_error=True).GetFileInformationByHandleEx
        query.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32)
        if not query(msvcrt.get_osfhandle(source.fileno()), 0, basic, ctypes.sizeof(basic)):
            raise ctypes.WinError(ctypes.get_last_error())
        changed = basic[3]
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, changed


def verify_original(path: Path, digest: str) -> None:
    """Require an independent regular file and rehash the pinned bytes on every retry."""
    try:
        with checked_media(path) as source:
            if checked_digest(path, source) != digest:
                raise PublicProblem("Original differs from the upload. Check the library.")
    except OSError as exc:
        raise PublicProblem("Cannot verify the original. Check the file and permissions.") from exc


def _move_original(source: BufferedReader, destination: Path) -> None:
    """One no-replace rename. A process exit can never strand a pair of hard links."""
    if sys.platform == "win32":
        # FILE_RENAME_INFO: ReplaceIfExists=false, no root handle, byte length, UTF-16 name.
        name = str(destination.absolute()).encode("utf-16-le")
        info = struct.pack("@IPI", 0, 0, len(name)) + name + b"\0\0"
        rename = ctypes.WinDLL("kernel32", use_last_error=True).SetFileInformationByHandle
        rename.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32)
        if not rename(msvcrt.get_osfhandle(source.fileno()), 3, info, len(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        return
    libc = ctypes.CDLL(None, use_errno=True)
    old, new = os.fsencode(source.name), os.fsencode(destination)
    if sys.platform == "darwin":
        status = libc.renamex_np(old, new, 4)  # RENAME_EXCL
    elif hasattr(libc, "renameat2"):
        status = libc.renameat2(-100, old, -100, new, 1)  # AT_FDCWD, RENAME_NOREPLACE
    else:
        raise PublicProblem("Atomic publication is unavailable. Use a supported local filesystem.")
    if status:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def publish_upload(upload: InputFile, destination: Path) -> None:
    """Keep both directories pinned while upgrading the decoder's read-only handle."""
    with staging_directory(destination.parent):
        reader = _decoding.get(None)
        if reader is not None and reader.name == str(upload.temp):
            # FFmpeg cannot share a handle with DELETE access. Verify again after reopening.
            reader.close()
        with _verified_upload(upload, _open_for_move) as source:
            try:
                _move_original(source, destination)
            except FileExistsError:
                verify_original(destination, upload.digest)
                return
            _check_identity(destination, source)


def discard_upload(upload: InputFile) -> None:
    """Remove only our own staging name, never a replacement left in its place."""
    with staging_directory(upload.temp.parent):
        try:
            current = upload.temp.lstat()
        except FileNotFoundError:
            return
        if current.st_nlink == 1 and os.path.samestat(upload.identity, current):
            upload.temp.unlink()


@contextmanager
def decoding_upload(upload: InputFile) -> Iterator[None]:
    """A durable worker retains its verified input on failure for an explicit retry."""
    with verified_upload(upload) as source:
        token = _decoding.set(source)
        try:
            yield
        finally:
            _decoding.reset(token)


@contextmanager
def processing_upload(upload: InputFile) -> Iterator[None]:
    """A synchronous import relinquishes its own staging name on exit."""
    try:
        with decoding_upload(upload):
            yield
    finally:
        discard_upload(upload)


def stage(root: Path, name: str, chunks: Iterable[bytes]) -> InputFile:
    return stage_at(root / "incoming", name, chunks)


def stage_audio(root: Path, name: str, chunks: Iterable[bytes]) -> InputFile:
    """Keep partial web imports and downloads out of the scan and the player."""
    directory = shared.staging(root) if shared.enabled(root) else root / "incoming"
    directory.mkdir(parents=True, exist_ok=True)
    return stage_at(directory, name, chunks)


def stage_at(directory: Path, name: str, chunks: Iterable[bytes]) -> InputFile:
    digest = hashlib.sha256()
    complete = False
    with staging_directory(directory) as folder:
        temp = folder / (uuid4().hex + Path(name).suffix.lower())
        handle = temp.open("xb")
        try:
            with handle:
                for chunk in chunks:
                    handle.write(chunk)
                    digest.update(chunk)
                if not handle.tell():
                    raise PublicProblem("The file is empty. Choose a complete recording.")
                handle.flush()
                os.fsync(handle.fileno())
                identity = os.fstat(handle.fileno())
            complete = True
            return InputFile(digest.hexdigest(), Path(name).name, temp, identity)
        finally:
            if not complete:
                temp.unlink()


def probe_format(path: Path) -> str:
    """The only demuxer allowed for this filename, including after publication."""
    suffix = path.suffix.lower()
    match suffix:
        case ".mov" | ".mp4" | ".m4v" | ".m4a":
            return "mov"
        case ".mkv" | ".webm":
            return "matroska"
        case ".avi" | ".mp3" | ".flac" | ".wav" | ".aac":
            return suffix[1:]
        case _:
            raise PublicProblem(
                "Unsupported media container. Select an original video or audio file."
            )


def probe(path: Path) -> Probe:
    """Reject playlists and mismatched containers before a demuxer can open other files."""
    raw = run(
        [
            "ffprobe",
            "-v",
            "error",
            *LOCAL,
            "-format_whitelist",
            probe_format(path),
            "-show_streams",
            "-show_format",
            "-of",
            "json",
            str(path),
        ],
        60,
    )
    return Probe.model_validate_json(raw)


def video_stream(info: Probe) -> Stream | None:
    """Use the full-length default camera, even when a small auxiliary track comes first."""
    cameras = [
        s
        for s in info.streams
        if s.codec_type == "video"
        and not s.disposition.get("attached_pic")
        and not s.disposition.get("timed_thumbnails")
    ]
    if len(cameras) < 2:
        return next(iter(cameras), None)
    preferred = [s for s in cameras if s.disposition.get("default")]
    if len(preferred) == 1 and preferred[0].duration:
        length = preferred[0].duration
        if all(s.duration and s.duration <= length + 0.05 for s in cameras):
            return preferred[0]
    raise PublicProblem(
        "Multiple video tracks without a clear full-length default. Import a single camera angle."
    )


def audio_stream(info: Probe) -> Stream | None:
    return next((s for s in info.streams if s.codec_type == "audio"), None)


def seconds(info: Probe, stream: Stream) -> float:
    duration = stream.duration or info.format.duration
    if not duration or not math.isfinite(duration) or duration <= 0:
        raise PublicProblem(
            "Cannot read a finite media duration. Verify that the file is complete."
        )
    return duration


class Packet(BaseModel):
    pts_time: float | None = None
    duration_time: float | None = None
    flags: str = ""


class Tail(BaseModel):
    packets: list[Packet]


def packet_end(path: Path, index: int, offset: float) -> float | None:
    """Read presentation timestamps, keeping the last decode sample's terminal hold."""
    seek = ["-read_intervals", f"{offset}%"] if offset > 0 else []
    tail = Tail.model_validate_json(
        run(
            [
                "ffprobe",
                "-v",
                "error",
                *LOCAL,
                "-select_streams",
                str(index),
                *seek,
                "-show_entries",
                "packet=pts_time,duration_time,flags",
                "-of",
                "json",
                str(path),
            ],
            60,
        )
    )
    # In MOV/MP4, the frame with the largest PTS can carry an earlier decode gap.
    visible = [packet for packet in tail.packets if "D" not in packet.flags]
    stamps = [packet.pts_time for packet in visible if packet.pts_time is not None]
    if not stamps:
        return None
    return max(stamps) + (visible[-1].duration_time or 0)


def camera_seconds(path: Path, info: Probe, video: Stream) -> float:
    """A reordered VFR stream's declared duration can precede the last displayed frame."""
    declared = seconds(info, video)
    # Even equal nominal and average rates can hide a long hold before the last B-frame.
    if not video.has_b_frames:
        return declared
    start = video.start_time if video.start_time is not None else info.format.start_time or 0.0
    # A seek can report success with zero packets. Widen the read, then omit the seek.
    for attempt, offset in enumerate((start + declared - 2, start + declared - 8, 0.0), 1):
        last = packet_end(path, video.index, offset)
        if last is not None:
            end = last - start
            # ffprobe reports individual fields to six decimal places.
            return declared if end <= declared + 0.000002 else end
        if attempt < 3:
            logger.warning(
                "camera_tail_retry",
                extra={"attempt": attempt, "stream_index": video.index, "offset": max(0.0, offset)},
            )
    raise PublicProblem(
        "Cannot verify the final video timestamps. Check the selected video stream and retry."
    )


def camera_input(path: Path, info: Probe, start: float) -> tuple[str, ...]:
    """Translate a cut from the first displayed frame to FFmpeg's container-relative seek."""
    video = video_stream(info)
    if video is None:
        raise PublicProblem("Choose a source with a video stream.")
    origin = info.format.start_time or 0.0
    frame = origin if video.start_time is None else video.start_time
    if not all(math.isfinite(v) for v in (start, frame, origin)) or start < 0:
        raise PublicProblem("The camera start timestamp or cut position is invalid.")
    return ("-ss", str(start + max(0.0, frame - origin)), "-i", str(path))


def room_filter(duration: float, rate: int) -> str:
    """Keep delayed sound delayed, then bound both leading and trailing silence to the cut."""
    return (
        f"aresample={rate}:async=1:first_pts=0,apad,atrim=duration={duration},asetpts=PTS-STARTPTS"
    )


def integrated_loudness(path: Path) -> float | None:
    """Measure the first audio stream in its native channel layout, before downmixing."""
    report = run(
        [
            *FFMPEG,
            *LOCAL,
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-af",
            "atrim=duration=1801,ebur128=metadata=1,ametadata=mode=print:key=lavfi.r128.I:file=-",
            "-f",
            "null",
            "-",
        ],
        180,
    )
    _, marker, tail = report.rpartition(b"lavfi.r128.I=")
    if not marker or not tail.strip():
        raise PublicProblem("No integrated loudness reported. Check FFmpeg's ebur128 filter.")
    try:
        value = float(tail.splitlines()[0])
    except ValueError as exc:
        raise PublicProblem("Invalid integrated loudness reported by FFmpeg.") from exc
    if not math.isfinite(value):
        raise PublicProblem("Non-finite integrated loudness reported by FFmpeg.")
    # FFmpeg reports its absolute gate when there are no audible blocks.
    return value if value > -70 else None


def decode_audio(path: Path, limit: float) -> Signal:
    """Music cues use time relative to the decoded track, independent of its container."""
    return audio_samples((*LOCAL, "-i", str(path)), limit)


def decode_room(path: Path, info: Probe, duration: float) -> Signal:
    source = (*LOCAL, *camera_input(path, info, 0), "-af", room_filter(duration, RATE))
    return audio_samples(source, duration)


def audio_samples(source: tuple[str, ...], limit: float) -> Signal:
    pcm = run(
        [
            *FFMPEG,
            *source,
            "-map",
            "0:a:0",
            "-t",
            str(limit),
            "-ac",
            "1",
            "-ar",
            str(RATE),
            "-f",
            "f32le",
            "pipe:1",
        ],
        180,
    )
    samples = np.frombuffer(pcm, dtype="<f4")
    if not len(samples) or not np.isfinite(samples).all():
        raise PublicProblem("Invalid audio samples. Select a decodable copy.")
    return samples


def fingerprint(path: Path) -> bytes:
    return run(
        [
            *FFMPEG,
            *LOCAL,
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-ac",
            "1",
            "-ar",
            "11025",
            "-f",
            "chromaprint",
            "-fp_format",
            "raw",
            "pipe:1",
        ],
        180,
    )
