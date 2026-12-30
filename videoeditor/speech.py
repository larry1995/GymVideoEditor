"""Offline speech cues on a gym-only edit, reusable across music mixes."""

import hashlib
from collections.abc import Iterable
from importlib import import_module
from pathlib import Path
from typing import Annotated, Literal, Protocol, Self, cast
from uuid import uuid4

import numpy as np
from filelock import FileLock
from pydantic import Field, ValidationError, model_validator

from .media import RATE, Signal, audio_stream, decode_audio, probe, seconds
from .models import PublicProblem, Record, Seconds

type Language = Literal["auto", "en", "zh"]
type ModelFile = Literal["config.json", "tokenizer.json", "vocabulary.txt", "model.bin"]
type Checksum = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class Caption(Record):
    start: Seconds
    end: Seconds
    # An unsegmented Whisper sentence can exceed a library item's display-name limit.
    text: str = Field(min_length=1, max_length=4096)

    @model_validator(mode="after")
    def valid_interval(self) -> Self:
        if self.end <= self.start:
            raise ValueError("The caption end must be after its start.")
        return self


class Transcript(Record):
    language: str | None
    captions: tuple[Caption, ...]
    message: str


class ModelFiles(Record):
    revision: str = Field(pattern=r"^[a-f0-9]{40}$")
    files: dict[ModelFile, Checksum] = Field(min_length=4, max_length=4)


class Word(Protocol):
    word: str
    start: float
    end: float


class Segment(Protocol):
    start: float
    end: float
    text: str
    words: list[Word] | None
    avg_logprob: float
    no_speech_prob: float


class Info(Protocol):
    language: str


class Recognizer(Protocol):
    def transcribe(
        self,
        audio: Signal,
        *,
        language: str | None,
        vad_filter: bool,
        vad_parameters: dict[str, int],
        beam_size: int,
        word_timestamps: bool,
        condition_on_previous_text: bool,
    ) -> tuple[Iterable[Segment], Info]: ...


class SpeechPackage(Protocol):
    def WhisperModel(
        self,
        path: str,
        *,
        device: str,
        compute_type: str,
        cpu_threads: int,
        local_files_only: bool,
    ) -> Recognizer: ...


def model_files() -> ModelFiles:
    return ModelFiles.model_validate_json(
        Path(__file__).with_name("speech_model.json").read_bytes()
    )


def check_path(path: Path) -> Path:
    if path.is_symlink() or path.is_junction() or (path.is_file() and path.stat().st_nlink != 1):
        raise PublicProblem("Use local speech files without links or junctions.")
    return path


def model_path(root: Path) -> Path:
    return check_path(check_path(root / "models") / "faster-whisper-small")


def installed(root: Path) -> bool:
    directory = model_path(root)
    return all(check_path(directory / name).is_file() for name in model_files().files)


def load_recognizer(directory: Path, manifest: ModelFiles) -> Recognizer:
    for name, digest in manifest.files.items():
        with check_path(directory / name).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                raise PublicProblem(
                    "Speech model checksum mismatch. Verify the installed model files."
                )
    try:
        package = cast(SpeechPackage, import_module("faster_whisper"))
    except (ImportError, OSError) as exc:
        raise PublicProblem(
            "Speech runtime unavailable. Restore the locked project dependencies."
        ) from exc
    try:
        return package.WhisperModel(
            str(directory), device="cpu", compute_type="int8", cpu_threads=4, local_files_only=True
        )
    except ValueError as exc:
        raise PublicProblem(
            "Cannot load local speech recognition. Check CPU int8 support and the installed model."
        ) from exc


def segment_cues(segment: Segment, duration: float) -> tuple[Caption, ...]:
    """Split on actual word times without inventing intermediate timestamps."""
    if not segment.text.strip() or (segment.no_speech_prob > 0.6 and segment.avg_logprob < -1):
        return ()
    if not segment.words:
        start, end = max(0.0, segment.start), min(duration, segment.end)
        return (Caption(start=start, end=end, text=segment.text),) if start < end else ()
    cues: list[Caption] = []
    group: list[Word] = []
    for word in segment.words:
        if group and (
            word.end - group[0].start > 4
            or word.start - group[-1].end > 0.45
            or (
                group[-1].word.rstrip().endswith((".", "!", "?", ",", "。", "！", "？", "，"))
                and group[-1].end - group[0].start >= 1.2
            )
            or len("".join(w.word for w in group)) + len(word.word) > 62
        ):
            cues.extend(word_cue(group, duration))
            group = []
        group.append(word)
    return (*cues, *word_cue(group, duration))


def word_cue(words: list[Word], duration: float) -> tuple[Caption, ...]:
    text = "".join(word.word for word in words).strip()
    start, end = max(0.0, words[0].start), min(duration, words[-1].end)
    if not text or end <= start:
        return ()
    return (Caption(start=start, end=end, text=text),)


def transcribe_audio(root: Path, samples: Signal, language: Language) -> Transcript:
    """Pass FFmpeg's mono float32 samples to Whisper, never a file or remote identifier."""
    manifest = model_files()
    if not installed(root):
        raise PublicProblem(
            "Install the local speech model with scripts/Install-VideoEditorSpeechModel.ps1."
        )
    cache = check_path(root / "captions")
    cache.mkdir(exist_ok=True)
    key = hashlib.sha256(f"cues-v2/{manifest.revision}/{language}/".encode())
    key.update(memoryview(samples))
    target = check_path(cache / f"{key.hexdigest()}.json")
    lock = check_path(cache / "inference.lock")
    with FileLock(lock, timeout=1800):
        if target.is_file():
            try:
                return Transcript.model_validate_json(target.read_bytes())
            except ValidationError as exc:
                raise PublicProblem(
                    "The local caption cache is damaged. Check the captions folder."
                ) from exc
        try:
            recognizer = load_recognizer(model_path(root), manifest)
            segments, info = recognizer.transcribe(
                samples,
                language=None if language == "auto" else language,
                beam_size=3,
                word_timestamps=True,
                vad_filter=True,
                # The first word can inherit the VAD window start after a long pause.
                vad_parameters={"speech_pad_ms": 120},
                condition_on_previous_text=False,
            )
            cues = tuple(c for s in segments for c in segment_cues(s, len(samples) / RATE))
        except MemoryError as exc:
            raise PublicProblem(
                "Not enough memory for speech recognition. Close other programs and retry."
            ) from exc
        except ValidationError as exc:
            raise PublicProblem(
                "The speech model returned an invalid caption. Check the recording and language."
            ) from exc
        except (OSError, RuntimeError) as exc:
            raise PublicProblem(
                "Local speech inference failed. Check the model and available memory."
            ) from exc
        message = "Review the timed transcript." if cues else "No speech detected."
        if any(len(cue.text) > 62 for cue in cues):
            message = "Review long captions and adjust their text or timing before export."
        result = Transcript(
            language=info.language if cues else None,
            captions=cues,
            message=message,
        )
        temp = cache / f"{uuid4().hex}.tmp"
        with temp.open("xb") as output:
            output.write(result.model_dump_json().encode())
        temp.replace(target)
        return result


def transcribe(root: Path, gym_audio: Path, language: Language) -> Transcript:
    """Use the synchronized original-sound timeline before any music is added."""
    info = probe(gym_audio)
    audio = audio_stream(info)
    if not audio:
        return Transcript(language=None, captions=(), message="No audio stream.")
    samples = decode_audio(gym_audio, seconds(info, audio))
    if float(np.max(np.abs(samples))) < 0.0001:
        return Transcript(language=None, captions=(), message="No speech detected.")
    return transcribe_audio(root, samples, language)
