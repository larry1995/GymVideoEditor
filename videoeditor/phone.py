"""Confirm the managed Immich binding before offering a phone test URL."""

import subprocess
from pathlib import Path
from typing import Literal

import httpx2 as httpx
from pydantic import ValidationError

from . import immich
from .models import PublicProblem, Record
from .network import NetworkProblem, direct, retry_read
from .storage import now

type PingStatus = Literal["pong", "denied", "failed"]
CHECK_SCRIPT = Path(__file__).resolve().parents[1] / "infrastructure/immich/Test-StudioWifi.ps1"


class PhoneCheck(Record):
    address: str
    wifi_ping: PingStatus
    detail: str
    checked: str


class Ping(Record):
    res: Literal["pong"]


def verify_binding(address: str) -> None:
    """Only accept the Studio Docker service on the current private Wi-Fi adapter."""
    try:
        subprocess.run(
            [
                "pwsh.exe",
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-File",
                str(CHECK_SCRIPT),
                "-Address",
                address,
                "-Port",
                str(immich.MANAGED_PORT),
            ],
            capture_output=True,
            check=True,
            timeout=8,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except FileNotFoundError as exc:
        raise PublicProblem("Install PowerShell 7 to check the private Wi-Fi address.") from exc
    except subprocess.TimeoutExpired as exc:
        raise PublicProblem(
            "Wi-Fi binding check timed out. Check Docker Desktop and retry."
        ) from exc
    except subprocess.CalledProcessError as exc:
        reason = {
            2: "The saved address no longer matches a single private Wi-Fi address.",
            3: "The dedicated Immich Studio server is not running.",
            4: "Immich Studio is not listening on the expected private Wi-Fi and loopback addresses.",
        }.get(
            exc.returncode,
            f"Could not verify the Windows and Docker bindings (exit {exc.returncode}).",
        )
        raise PublicProblem(f"{reason} Run Start-Immich.cmd on trusted Wi-Fi and retry.") from exc


def ping(address: str) -> tuple[PingStatus, str]:
    """Probe only the server's public health route. Never send credentials or follow redirects."""

    def read() -> bytes:
        with direct(httpx.Request("GET", address + "/api/server/ping"), 1.5) as response:
            return response.raise_for_status().read()

    try:
        Ping.model_validate_json(retry_read(read, "Immich ping"))
    except (NetworkProblem, httpx.InvalidURL):
        return "failed", "Check the direct Immich address in Preferences."
    except httpx.HTTPStatusError as exc:
        return "failed", f"GET /api/server/ping returned HTTP {exc.response.status_code}."
    except httpx.HTTPError as exc:
        if isinstance(exc, httpx.ConnectError) and str(exc).startswith("[WinError 10013]"):
            return "denied", "Windows denied the PC's connection (WinError 10013)."
        return "failed", f"GET /api/server/ping failed on the PC ({type(exc).__name__})."
    except ValidationError:
        return "failed", "GET /api/server/ping returned an unexpected response."
    return "pong", "Immich answered pong on this PC."


def check(root: Path) -> PhoneCheck:
    """A local check cannot establish that the iPhone can reach the PC."""
    address = immich.phone_address(root)
    verify_binding(address)
    local, reason = ping(immich.MANAGED_ADDRESS)
    if local != "pong":
        raise PublicProblem(
            f"Immich loopback check failed. {reason} Run Start-Immich.cmd and retry."
        )
    status, detail = ping(address)
    return PhoneCheck(
        address=address,
        wifi_ping=status,
        detail=f"{detail} Test the QR code in Safari on the iPhone to confirm access.",
        checked=now(),
    )
