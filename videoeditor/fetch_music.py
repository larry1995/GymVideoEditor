"""Choose a reviewed download and leave the verified original in Inbox for a normal scan."""

from pathlib import Path

from . import shared
from .catalog import catalog
from .downloads import AudioFormat, release_name, verified_file, verified_lossless
from .models import Problem
from .releases import BY_ID, Release, origin
from .scan_music import prepare_library, scan_once
from .storage import preferences, verified_music_file


def choices(root: Path) -> dict[str, tuple[Release, AudioFormat]]:
    """Never offer a blocked track, an unreviewed URL or a second copy of a stored format."""
    local = {t.id: t for t in catalog(root) if t.local_name}
    blocked = set(preferences(root).blocked)
    options: dict[str, tuple[Release, AudioFormat]] = {}
    for number, (key, release) in enumerate(BY_ID.items(), 1):
        if key in blocked:
            continue
        track = local.get(key)
        if not track or track.download:
            options[str(number)] = (release, "MP3")
        if release.lossless and (
            not track or (track.lossless and not track.lossless.local and not track.needs_scan)
        ):
            options[f"{number}L"] = (release, release.lossless.format)
    return options


def deliver(root: Path, release: Release, encoding: AudioFormat) -> Path:
    """Publish the complete download under its final name without overwriting an existing file."""
    edition = release.lossless
    if encoding == "MP3":
        upload = verified_file(root, release)
    elif edition and encoding == edition.format:
        upload = verified_lossless(root, release, edition)
    else:
        raise Problem("Select one of the listed formats for this recording.")
    try:
        destination = shared.below(shared.inbox(root), upload.name)
        if not verified_music_file(destination, upload.digest):
            try:
                destination.hardlink_to(upload.temp)
            except FileExistsError as exc:
                raise Problem(
                    f"Another recording occupies {upload.name}. Move it aside first."
                ) from exc
        return destination
    finally:
        upload.temp.unlink(missing_ok=True)


def main() -> None:
    root = prepare_library()
    menu = choices(root)
    if not menu:
        print("No additional reviewed formats are available for your library.")
        return
    print("Choose a recording and format. L selects a lossless original.\n")
    for key, (release, encoding) in menu.items():
        print(f"  {key:>3}   {release_name(release, encoding)}")
    pick = input("\nEnter the code, or press Enter to cancel: ").strip().upper()
    if not pick:
        return
    if pick not in menu:
        raise Problem("Unknown selection. Enter the code next to a recording.")
    selected, encoding = menu[pick]
    source = origin(selected)
    print(f"\n{source.url}\n{source.terms}\n{source.notice}")
    print(f"Verified in Music/Inbox: {deliver(root, selected, encoding).name}")
    scan_once(root)


if __name__ == "__main__":
    main()
