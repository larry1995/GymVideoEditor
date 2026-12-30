"""Explicit opt-in client for an independently installed ACE-Step 1.5 server on loopback."""

import json
import os
from pathlib import Path
from time import monotonic, sleep

from pydantic import BaseModel, Field, HttpUrl, TypeAdapter

from .library import index_audio
from .media import stage
from .models import Name, PublicProblem, Record, Song
from .network import request
from .pose import Progress


class Generate(Record):
    prompt: Name
    duration: int = Field(ge=15, le=120)


class Submission(BaseModel):
    data: dict[str, str | int | None]


class TaskState(BaseModel):
    task_id: str
    status: int
    result: str | None = None


class Query(BaseModel):
    data: list[TaskState]


class Output(BaseModel):
    file: str


def generate(root: Path, options: Generate, progress: Progress) -> str:
    if not os.getenv("ACE_STEP_URL"):
        raise PublicProblem("ACE-Step is disabled. Configure a local ACE_STEP_URL first.")
    address = HttpUrl(os.environ["ACE_STEP_URL"])
    if (
        address.host not in ("127.0.0.1", "localhost", "[::1]")
        or address.query
        or address.username
        or address.password
    ):
        raise PublicProblem("Only a local ACE-Step server is supported.")
    base = str(address).rstrip("/")
    headers = {"Content-Type": "application/json"}
    if os.getenv("ACE_STEP_API_KEY"):
        headers["Authorization"] = "Bearer " + os.environ["ACE_STEP_API_KEY"]
    payload = json.dumps(
        {
            "prompt": options.prompt,
            "lyrics": "[Instrumental]",
            "batch_size": 1,
            "audio_duration": options.duration,
            "audio_format": "flac",
        }
    ).encode()
    progress(0.05, "Submitting to local ACE-Step")
    submitted = Submission.model_validate_json(
        request("POST", base + "/release_task", headers, payload)
    )
    task = str(submitted.data["task_id"])
    query = json.dumps({"task_id_list": [task]}).encode()
    limit = monotonic() + 900
    while monotonic() < limit:
        sleep(3)
        response = Query.model_validate_json(
            request("POST", base + "/query_result", headers, query)
        )
        item = next((s for s in response.data if s.task_id == task), None)
        if not item:
            raise PublicProblem(
                "ACE-Step did not return the requested task. Check the local service."
            )
        if item.status == 2:
            raise PublicProblem(
                "ACE-Step generation failed. Check the local service and generation settings."
            )
        if item.status == 1 and item.result:
            files = TypeAdapter(list[Output]).validate_json(item.result)
            if not files or not files[0].file.startswith("/v1/audio?"):
                raise PublicProblem(
                    "ACE-Step returned no supported audio URL. Check the service version."
                )
            progress(0.8, "Analyzing generated audio")
            audio = request("GET", base + files[0].file, headers, None)
            staged = stage(root, f"ACE-Step {task[:8]}.flac", (audio,))
            return index_audio(
                root, staged, Song(title=f"Generated {task[:8]}", artist="ACE-Step"), None
            ).id
        progress(0.3, "Generating instrumental on local ACE-Step")
    raise PublicProblem("ACE-Step was still pending after 15 minutes. Check the local service.")
