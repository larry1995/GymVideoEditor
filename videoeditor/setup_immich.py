"""Initialize only VideoEditor's dedicated localhost Immich deployment."""

import argparse
import ctypes
import json
import secrets
from pathlib import Path
from uuid import UUID

import keyring
from dotenv import load_dotenv
from keyring.errors import KeyringError
from pydantic import BaseModel, HttpUrl, SecretStr, ValidationError

from . import immich
from .models import Problem
from .network import request
from .storage import editor_root

ADDRESS = immich.MANAGED_ADDRESS
API = ADDRESS + "/api"
OWNER_FILE = Path(__file__).resolve().parents[1] / "infrastructure/immich/studio/owner.local"
LOGIN = (
    OWNER_FILE.read_text(encoding="utf-8").strip()
    if OWNER_FILE.exists()
    else "studio@example.invalid"
)
HEADERS = {"Content-Type": "application/json"}
PERMISSIONS = (
    "asset.read",
    "asset.view",
    "asset.download",
    "asset.upload",
    "album.read",
    "albumAsset.create",
)


class Server(BaseModel):
    isInitialized: bool
    maintenanceMode: bool


class Login(BaseModel):
    accessToken: SecretStr
    userEmail: str
    userId: UUID


class Issued(BaseModel):
    secret: SecretStr
    permissions: list[str]


def account_id(root: Path) -> str:
    return f"{immich.vault_id(root)}.InitialLogin.{immich.MANAGED_PORT}"


def bootstrap_password(root: Path, server: Server) -> str:
    cached = keyring.get_password(account_id(root), LOGIN)
    if server.isInitialized:
        if not cached:
            raise Problem(
                "This Immich server already has an owner. Connect with an API key in VideoEditor."
            )
        return cached
    password = cached or secrets.token_urlsafe(21)
    if not cached:
        keyring.set_password(account_id(root), LOGIN, password)
    payload = {"email": LOGIN, "name": "VideoEditor", "password": password}
    request("POST", API + "/auth/admin-sign-up", HEADERS, json.dumps(payload).encode())
    return password


def setup(root: Path) -> None:
    current = immich.status(root)
    if current.environment or (current.address and current.address != ADDRESS):
        raise Problem(
            "A different or environment-managed connection exists. Its settings were preserved."
        )
    config = Server.model_validate_json(request("GET", API + "/server/config", {}, None))
    if config.maintenanceMode:
        raise Problem("Immich is in maintenance mode. Finish maintenance before setup.")
    if current.configured:
        if current.albums:
            immich.checked_albums(root, immich.connect(root))
        else:
            immich.bind_albums(root)
        print("Existing connection and private albums verified.")
        return
    password = bootstrap_password(root, config)
    credentials = json.dumps({"email": LOGIN, "password": password}).encode()
    login = Login.model_validate_json(request("POST", API + "/auth/login", HEADERS, credentials))
    headers = {**HEADERS, "Authorization": "Bearer " + login.accessToken.get_secret_value()}
    client = immich.Session(API, headers)
    try:
        if login.userEmail != LOGIN:
            raise Problem("The server returned a different account than requested.")
        albums = immich.list_albums(client)
        for name in (immich.RAW_ALBUM, immich.EDITED_ALBUM):
            if immich.personal_album(albums, name) is None:
                immich.create_album(client, name)
        payload = json.dumps(
            {"name": "VideoEditor album sync", "permissions": PERMISSIONS}
        ).encode()
        issued = Issued.model_validate_json(request("POST", API + "/api-keys", headers, payload))
        if set(issued.permissions) != set(PERMISSIONS):
            raise Problem(
                "Unexpected API permissions. Review the VideoEditor key under Account settings."
            )
        immich.configure(root, immich.Connection(url=HttpUrl(ADDRESS), key=issued.secret))
        immich.bind_albums(root)
    finally:
        request("POST", API + "/auth/logout", headers, b"{}")
    print(
        "Local Immich owner, restricted API key and private Gym_Raw / Gym_Edited albums configured."
    )


def show_initial_login(service: str, address: str) -> None:
    """Show the bootstrap password only in a local, user-requested Windows dialog."""
    secret = keyring.get_password(service, LOGIN)
    if not secret:
        raise Problem("No initial password is stored for this Windows user and project.")
    text = (
        f"Local Immich    {address}\n\nEmail    {LOGIN}\nInitial password    {secret}\n\n"
        "This is the initial password only. Change it in Immich after signing in. "
        "Use your new password on the iPhone."
    )
    ctypes.windll.user32.MessageBoxW(None, text, "VideoEditor - Immich sign-in", 0x40040)


def main() -> None:
    parser = argparse.ArgumentParser(description="VideoEditor Immich setup")
    parser.add_argument("action", choices=("initialize", "login", "previous-login"))
    options = parser.parse_args()
    load_dotenv(Path(".env"))
    root = editor_root()
    if options.action == "initialize":
        root.mkdir(parents=True, exist_ok=True)
        setup(root)
    elif options.action == "login":
        show_initial_login(account_id(root), ADDRESS)
    else:
        show_initial_login(immich.vault_id(root) + ".InitialLogin", "http://127.0.0.1:2283")


if __name__ == "__main__":
    try:
        main()
    except Problem as exc:
        raise SystemExit(str(exc)) from None
    except ValidationError:
        raise SystemExit(
            "Unexpected Immich response. Check the local service and version."
        ) from None
    except (OSError, KeyringError):
        raise SystemExit(
            "Check the local editor directory and Windows Credential Manager."
        ) from None
