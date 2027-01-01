"""Check tempo support and ranking with synthetic pulses. Uses no music, network or fake imports."""

import hashlib
import random
import sys
import wave
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Lock

import pytest
from mediafile import MediaFile

from videoeditor import collection, editing, shared
from videoeditor.catalog import catalog, import_entries
from videoeditor.editing import QueuedRender, freeze_render, prepare
from videoeditor.footage import plan_cut
from videoeditor.library import index_audio, refresh_analyses, refresh_analysis, retag
from videoeditor.matching import points, rank, recommendations, score, styles
from videoeditor.media import RATE, Signal, run, stage_audio
from videoeditor.models import (
    AudioAnalysis,
    Choice,
    Entry,
    Listing,
    Match,
    MatchRequest,
    Preferences,
    Problem,
    PublicProblem,
    RenderRequest,
    Song,
    Track,
)
from videoeditor.rhythm import ANALYSIS_VERSION, analyze_audio
from videoeditor.storage import (
    database,
    get_audio,
    initialize,
    preferences,
    save_preferences,
)

from .m3_vectors import (
    CATALOG,
    CLIP,
    MEASURED,
    NO_AUDIO,
    PAIRS,
    PREFERENCES,
    PULSES,
    REQUEST,
    TOP_FIVE,
    USED_DAYS_AGO,
    Pulses,
    grid,
    key,
    render,
    track,
)
from .test_safety import rendered

# The 64 ms analysis window reports an attack 10 to 20 ms early, less than one frame at 30 fps.
TIMING = 0.025
RECENT = {song for song, days in USED_DAYS_AGO.items() if days < 14}
CUT = plan_cut(CLIP.analysis, REQUEST.settings)


def pick(
    tracks: tuple[Track, ...],
    request: MatchRequest = REQUEST,
    prefs: Preferences = PREFERENCES,
    used: set[str] = RECENT,
) -> tuple[Match, ...]:
    return rank(tracks, CLIP, request, CUT, prefs, used, set())


def total(song: Track, prefs: Preferences = PREFERENCES, request: MatchRequest = REQUEST) -> float:
    return points(score(song, CLIP, request, CUT, prefs, set(), set()))


def assert_no_tempo(found: AudioAnalysis) -> None:
    assert found.bpm is found.tempo_confidence is found.downbeat_confidence is None
    assert found.beats == found.downbeats == ()


@pytest.mark.parametrize("case", [p for p in PULSES if p.bpm], ids=lambda p: p.name)
def test_supported_pulses(case: Pulses) -> None:
    """Report every sounding beat once, nothing inside a gap, and bars only for real accents."""
    found = analyze_audio(render(case))
    assert found.bpm == pytest.approx(case.bpm, abs=0.2)
    assert found.tempo_confidence and found.tempo_confidence > 0.8
    assert found.onsets == pytest.approx(case.times, abs=TIMING)
    assert len(found.onset_strengths) == len(found.onsets)
    assert all(0 < strength <= 1 for strength in found.onset_strengths)
    if case.name == "gap":
        assert found.transitions == pytest.approx((3, 5), abs=found.curve_interval)
    else:
        assert not found.transitions
    assert found.beats == pytest.approx(case.times, abs=TIMING)
    assert found.downbeats == pytest.approx(case.accents, abs=TIMING)
    assert found.downbeat_confidence == (1 if case.accents else None)


@pytest.mark.parametrize(("bpm", "split"), [(90, 2), (120, 3), (120, 4), (145, 3), (160, 4)])
def test_primary_pulse_with_softer_subdivisions(bpm: int, split: int) -> None:
    """Keep the primary beat when quieter attacks fill every interval."""
    ticks = grid(bpm * split, 0.25, 30)
    primary = ticks[::split]
    found = analyze_audio(render(Pulses("subdivided", bpm, ticks, primary, 30)))
    assert found.bpm == pytest.approx(bpm, abs=0.2)
    assert found.beats == pytest.approx(primary, abs=TIMING)
    assert found.tempo_confidence and found.tempo_confidence > 0.8


@pytest.mark.parametrize(("bpm", "split"), [(145, 1), (145, 3), (160, 4), (174, 4), (180, 1)])
def test_bar_accent_does_not_halve_a_fast_pulse(bpm: int, split: int) -> None:
    for duration in (12, 30):
        ticks = grid(bpm * split, 0.25, duration)
        times = ticks[::split]
        accents = times[::4]
        pulse = render(Pulses("pulse", bpm, ticks, times, duration))
        bars = render(Pulses("bar", bpm, accents, duration=duration))
        found = analyze_audio(0.5 * pulse + bars)
        assert found.bpm == pytest.approx(bpm, abs=0.2)
        assert found.onsets == pytest.approx(ticks, abs=TIMING)
        assert found.beats == pytest.approx(times, abs=TIMING)
        assert found.downbeats == pytest.approx(accents, abs=TIMING)
        assert found.tempo_confidence == found.downbeat_confidence == 1


def test_equal_pulses_have_no_bars() -> None:
    """A level difference of 0.4 dB is not an accent, at tempos that fall between 10 ms frames."""
    for bpm in (70, 100, 128, 145, 174):
        times = grid(bpm, 0.5, 12)
        louder = Pulses("slightly louder", bpm, times[1::4], duration=12)
        samples = render(Pulses("equal", bpm, times, duration=12)) + 0.05 * render(louder)
        found = analyze_audio(samples)
        assert found.bpm == pytest.approx(bpm, abs=0.2)
        assert found.beats == pytest.approx(times, abs=TIMING)
        assert found.downbeats == () and found.downbeat_confidence is None


def test_missing_pulses() -> None:
    """A steady tempo survives lost attacks, but a lost attack is never reported as a beat."""
    dropped = random.Random(7)
    full = grid(120, 0.5, 20)
    patterns = [
        tuple(time for number, time in enumerate(full) if number % 3 != 2),
        *(tuple(time for time in full if dropped.random() > 0.3) for _ in range(5)),
    ]
    for times in patterns:
        found = analyze_audio(render(Pulses("missing", 120, times, duration=20)))
        assert found.bpm == pytest.approx(120, abs=0.2)
        assert found.beats == pytest.approx(times, abs=TIMING)
        assert found.downbeats == ()


def test_irregular_pulses_have_no_tempo() -> None:
    irregular = next(case for case in PULSES if case.name == "irregular")
    found = analyze_audio(render(irregular))
    assert found.onsets == pytest.approx(irregular.times, abs=TIMING)
    assert_no_tempo(found)
    spacing = random.Random(11)
    for _ in range(20):
        times = [0.3]
        while times[-1] < 9:
            times.append(times[-1] + 0.12 + spacing.expovariate(2.2))
        case = Pulses("random", None, tuple(time for time in times if time < 11.9), duration=12)
        assert_no_tempo(analyze_audio(render(case)))


def test_too_little_sound() -> None:
    """Four pulses fit almost any tempo. Silence is refused as before."""
    assert_no_tempo(analyze_audio(render(Pulses("short", None, grid(120, 0.5, 2.2), duration=4))))
    with pytest.raises(Problem, match="non-silent"):
        analyze_audio(render(Pulses("silence", None, ())))


def test_silence_cannot_establish_a_tempo() -> None:
    """Two pairs have no shared phase. Extending the silence cannot add evidence."""
    for second in (2.75, 27.75, 28.0):
        case = Pulses("pairs", None, (0.5, 1.0, second, second + 0.5), duration=30)
        found = analyze_audio(render(case))
        assert found.onsets == pytest.approx(case.times, abs=TIMING)
        assert_no_tempo(found)


def test_ranked_five() -> None:
    top = pick(CATALOG)
    assert tuple(match.track.id for match in top) == TOP_FIVE
    assert all(match.factors and all(f.reason for f in match.factors) for match in top)
    order = random.Random(5)
    twins = tuple(track(f"twin {number}", genres=("Rock",)) for number in range(7))
    for songs in (CATALOG, twins):
        for _ in range(10):
            assert pick(tuple(order.sample(songs, len(songs)))) == pick(songs)


@pytest.mark.parametrize("name", PAIRS)
def test_single_differences(name: str) -> None:
    better, worse = PAIRS[name]
    assert total(better) > total(worse)


def test_strong_songs_keep_their_order() -> None:
    """Several songs can show 100 points. Their full totals decide, not their IDs."""
    songs = tuple(track(f"strong {n}", genres=("Phonk",), **MEASURED) for n in range(4))
    artists = tuple(f"Maker strong {n}" for n in range(4))
    for favorite in songs:
        prefs = PREFERENCES.model_copy(update={"artists": artists, "favorites": (favorite.id,)})
        top = pick(songs, prefs=prefs)
        assert top[0].track == favorite
        assert [match.score for match in top] == [100, 100, 100, 100]


@pytest.mark.parametrize("facts", [{}, MEASURED], ids=["metadata only", "local audio"])
def test_repeated_use(facts: dict[str, object]) -> None:
    """Each earlier use lowers a song. An export in the last two weeks lowers it most."""
    songs = tuple(track(f"use {n}", genres=("Rock",), uses=n, **facts) for n in range(6))
    assert [m.track.uses for m in pick(songs[::-1], used=set())] == [0, 1, 2, 3, 4]
    assert [m.track.uses for m in pick(songs, used={songs[0].id})] == [1, 2, 3, 4, 5]


def test_missing_local_audio() -> None:
    """Metadata stays suggested but is never offered as playable or given measured features."""
    local = REQUEST.model_copy(update={"pool": "local"})
    assert pick((NO_AUDIO, track("another")), local) == ()
    assert all(match.track.local for match in pick(CATALOG, local))
    unmetered = track("unmetered", genres=("Phonk",), **{**MEASURED, "bpm": None})
    for song in (NO_AUDIO, unmetered):
        (match,) = pick((song,))
        assert not any("BPM" in factor.reason for factor in match.factors)


def test_preferences_and_presets() -> None:
    song = track("choice", language="Test language")
    for change in ({"favorites": (song.id,)}, {"languages": ("test LANGUAGE",)}):
        assert total(song, PREFERENCES.model_copy(update=change)) > total(song)
    phonk, film = track("one", genres=("Phonk",)), track("two", genres=("Cinematic",))
    for preset, suited, other in (("phonk", phonk, film), ("cinematic", film, phonk)):
        request = REQUEST.model_copy(update={"preset": preset})
        assert total(suited, request=request) > total(suited)
        assert total(other, request=request) == total(other)
    assert styles(track("three", genres=("Brazilian Phonk",))) == {"Phonk", "Brazilian Phonk"}
    assert styles(track("four", genres=("Industrial Techno",))) == {"Industrial Techno"}


def test_earlier_records_still_load() -> None:
    """Saved analyses and preferences from before these fields stay valid."""
    analysis = analyze_audio(render(PULSES[0]))
    old = analysis.model_dump_json(exclude={"tempo_confidence", "downbeat_confidence"})
    assert AudioAnalysis.model_validate_json(old).tempo_confidence is None
    saved = PREFERENCES.model_dump_json(exclude={"favorites", "languages"})
    assert Preferences.model_validate_json(saved) == PREFERENCES
    assert MatchRequest.model_validate({"settings": {}, "pool": "all"}) == REQUEST


def recording(root: Path, name: str, case: Pulses) -> str:
    """Import a real file of synthetic pulses and return its song ID."""
    source = root / name
    with wave.open(str(source), "wb") as output:
        output.setparams((1, 2, RATE, 0, "NONE", ""))
        output.writeframes((render(case) * 32000).astype("<i2").tobytes())
    return index_audio(root, stage_audio(root, name, [source.read_bytes()]), None, None).id


def make_earlier(root: Path, song: str) -> str:
    """Store what the earlier version saved: a tempo and bars without any confidence."""
    with database(root) as db:
        db.execute(
            """UPDATE local_music SET analysis=json_set(json_remove(analysis,
               '$.onset_strengths','$.transitions','$.loudness_lufs',
               '$.tempo_confidence','$.downbeat_confidence','$.analysis_version'),
               '$.bpm',150.3,'$.downbeats',json('[0.5,2.1]')) WHERE song_id=?""",
            (song,),
        )
        row = db.execute("SELECT analysis FROM local_music WHERE song_id=?", (song,)).fetchone()
    return str(row["analysis"])


def test_refresh_missing_v4_primary_pulse_once(tmp_path: Path) -> None:
    initialize(tmp_path)
    ticks = grid(480, 0.25, 30)
    case = Pulses("subdivided", 120, ticks, ticks[::4], 30)
    song = recording(tmp_path, "Maker - Pulse.wav", case)
    with database(tmp_path) as db:
        db.execute(
            """UPDATE local_music SET analysis=json_set(analysis,'$.analysis_version',4,
               '$.bpm',NULL,'$.tempo_confidence',NULL,'$.beats',json('[]'))
               WHERE song_id=?""",
            (song,),
        )
    before = catalog(tmp_path)[0]
    assert before.analysis_state == "earlier" and before.bpm is None
    assert refresh_analyses(tmp_path, lambda: False) == 1
    after = get_audio(tmp_path, song)[1]
    assert after.analysis_version == ANALYSIS_VERSION
    assert after.bpm == pytest.approx(120, abs=0.2)
    assert after.beats == pytest.approx(case.accents, abs=TIMING)
    assert refresh_analyses(tmp_path, lambda: False) == 0


def test_refresh_half_rate_v5_once(tmp_path: Path) -> None:
    initialize(tmp_path)
    beats = grid(160, 0.25, 30)
    song = recording(tmp_path, "Maker - Bars.wav", Pulses("bars", 160, beats, beats[::4], 30))
    source, fresh = get_audio(tmp_path, song)
    earlier = fresh.model_copy(
        update={
            "analysis_version": 5,
            "bpm": 80,
            "beats": fresh.beats[::2],
            "downbeats": (),
            "downbeat_confidence": None,
        }
    )
    with database(tmp_path) as db:
        db.execute(
            "UPDATE local_music SET analysis=? WHERE song_id=?", (earlier.model_dump_json(), song)
        )
    assert catalog(tmp_path)[0].analysis_state == "earlier"
    assert refresh_analyses(tmp_path, lambda: False) == 1
    assert get_audio(tmp_path, song) == (source, fresh)
    assert fresh.beats == pytest.approx(beats, abs=TIMING)
    assert fresh.downbeats == pytest.approx(beats[::4], abs=TIMING)
    (match,) = recommendations(tmp_path, CLIP, REQUEST).matches
    assert match.track.bpm == pytest.approx(160, abs=0.2)
    assert any("BPM" in factor.reason and factor.points > 0 for factor in match.factors)
    assert refresh_analyses(tmp_path, lambda: False) == 0


def test_sparse_cached_tempo_never_earns_points(tmp_path: Path) -> None:
    initialize(tmp_path)
    case = Pulses("pairs", None, (0.5, 1.0, 27.75, 28.25), duration=30)
    song = recording(tmp_path, "Maker - Pairs.wav", case)
    with database(tmp_path) as db:
        db.execute(
            """UPDATE local_music SET analysis=json_set(analysis,'$.analysis_version',3,
               '$.bpm',120,'$.tempo_confidence',0.664,'$.beats',json('[0.49,0.99]'))
               WHERE song_id=?""",
            (song,),
        )
    (match,) = recommendations(tmp_path, CLIP, REQUEST).matches
    assert match.track.analysis_state == "earlier"
    assert match.track.bpm is match.track.tempo_confidence is None
    assert not any("BPM" in factor.reason for factor in match.factors)
    assert refresh_analysis(tmp_path, song)
    assert_no_tempo(get_audio(tmp_path, song)[1])
    assert not refresh_analysis(tmp_path, song)


def saved_songs(root: Path) -> list[tuple[object, ...]]:
    with database(root) as db:
        rows = db.execute("SELECT song_id,digest,name,path,fingerprint,tags FROM local_music")
        return [tuple(row) for row in rows]


def test_earlier_analysis_is_refreshed(tmp_path: Path) -> None:
    """The label goes away with the unsupported tempo. Tags, identity and settings stay."""
    initialize(tmp_path)
    steady = recording(tmp_path, "Maker - Steady.wav", Pulses("s", 128, grid(128, 0.5, 20), (), 20))
    irregular = next(case for case in PULSES if case.name == "irregular")
    loose = recording(tmp_path, "Maker - Loose.wav", irregular)
    for song in (steady, loose):
        make_earlier(tmp_path, song)
    save_preferences(tmp_path, PREFERENCES.model_copy(update={"favorites": (loose,)}))
    before = saved_songs(tmp_path)
    for track_ in catalog(tmp_path):
        assert track_.analysis_state == "earlier" and track_.bpm == 150.3
        assert "earlier analysis" in (track_.analysis_summary or "")
        match = score(track_, CLIP, REQUEST, CUT, PREFERENCES, set(), set())
        reasons = [factor.reason for factor in match.factors]
        assert "Earlier analysis · tempo and bars not checked yet" in reasons

    assert refresh_analyses(tmp_path, lambda: True) == 0
    assert refresh_analyses(tmp_path, lambda: False) == 2
    assert refresh_analyses(tmp_path, lambda: False) == 0
    songs = {track_.id: track_ for track_ in catalog(tmp_path)}
    assert all(track_.analysis_state == "current" for track_ in songs.values())
    _, refreshed = get_audio(tmp_path, steady)
    assert refreshed.loudness_lufs is not None and -70 < refreshed.loudness_lufs < 0
    assert len(refreshed.onset_strengths) == len(refreshed.onsets) > 0
    assert songs[steady].bpm == pytest.approx(128, abs=0.2)
    assert songs[loose].bpm is None
    assert (songs[loose].analysis_summary or "").startswith("No steady beat found")
    assert saved_songs(tmp_path) == before
    assert preferences(tmp_path).favorites == (loose,)


def test_unreadable_recording_keeps_its_earlier_analysis(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A file that cannot be used must not lose its saved result or stop the other songs."""
    initialize(tmp_path)
    # The newest song is refreshed first, so the failure comes before the intact file.
    names = ("intact", "changed", "missing", "undecodable")
    songs = {
        name: recording(tmp_path, f"Maker - {name}.wav", Pulses(name, 120, grid(120, 0.3 + n / 9)))
        for n, name in enumerate(names)
    }
    saved = {name: make_earlier(tmp_path, song) for name, song in songs.items()}
    with database(tmp_path) as db:
        paths = {
            row[0]: tmp_path / row[1] for row in db.execute("SELECT song_id,path FROM local_music")
        }
    paths[songs["changed"]].write_bytes(b"different bytes")
    paths[songs["missing"]].unlink()
    paths[songs["undecodable"]].write_bytes(b"not audio")
    with database(tmp_path) as db:
        db.execute(
            "UPDATE local_music SET digest=? WHERE song_id=?",
            (hashlib.sha256(b"not audio").hexdigest(), songs["undecodable"]),
        )
    assert refresh_analyses(tmp_path, lambda: False) == 1
    # Unavailable files already show in the library. Only an unexpected failure is logged.
    assert [record.message for record in caplog.records] == ["music_analysis_not_refreshed"]
    with database(tmp_path) as db:
        after = dict(db.execute("SELECT song_id,analysis FROM local_music").fetchall())
    assert after[songs["changed"]] == saved["changed"]
    assert after[songs["missing"]] == saved["missing"]
    assert after[songs["undecodable"]] == saved["undecodable"]
    # An export refreshes its song directly and must refuse different audio as well.
    with pytest.raises(Problem, match="recording changed"):
        refresh_analysis(tmp_path, songs["changed"])
    refreshed = AudioAnalysis.model_validate_json(after[songs["intact"]])
    assert refreshed.analysis_version == ANALYSIS_VERSION


def test_export_refreshes_only_the_chosen_song(tmp_path: Path) -> None:
    """Timing never uses unchecked bars, also when no library scan has run."""
    initialize(tmp_path)
    chosen, other = (
        recording(
            tmp_path, f"Maker - {n}.wav", Pulses(str(n), 120, grid(120, 0.5 + n / 9, 30), (), 30)
        )
        for n in range(2)
    )
    for song in (chosen, other):
        make_earlier(tmp_path, song)
    request = RenderRequest.model_validate(
        {
            "settings": {},
            "choices": [Choice(track_id=chosen)],
            "mode": "local",
            "platform": "TikTok",
            "aspect": "source",
            "permission": True,
        }
    )
    (version,) = prepare(tmp_path, freeze_render(tmp_path, request), CUT)
    assert version.track and version.track.bpm == pytest.approx(120, abs=0.2)
    states = {track_.id: track_.analysis_state for track_ in catalog(tmp_path)}
    assert states == {chosen: "current", other: "earlier"}


def test_queued_mix_refuses_reassigned_song_during_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    initialize(tmp_path)
    first, second = (
        recording(tmp_path, f"Maker - {title}.wav", Pulses(title, bpm, grid(bpm, 0.5, 30), (), 30))
        for title, bpm in (("First", 120), ("Second", 150))
    )
    make_earlier(tmp_path, first)
    request = RenderRequest(
        settings=REQUEST.settings,
        choices=(Choice(track_id=first),),
        mode="local",
        platform="TikTok",
        aspect="source",
        permission=True,
    )
    queued = QueuedRender.model_validate_json(freeze_render(tmp_path, request).model_dump_json())

    def refresh_then_retag(root: Path, song: str) -> bool:
        assert song == first and refresh_analysis(root, song)
        retag(root, first, Song(artist="Maker", title="Moved"))
        assert retag(root, second, Song(artist="Maker", title="First")) == first
        return True

    monkeypatch.setattr("videoeditor.editing.refresh_analysis", refresh_then_retag)
    with pytest.raises(PublicProblem, match="confirm permission"):
        prepare(tmp_path, queued, CUT)
    with pytest.raises(PublicProblem, match="confirm permission"):
        prepare(tmp_path, QueuedRender.model_validate(request.model_dump()), CUT)
    (chosen,) = prepare(tmp_path, freeze_render(tmp_path, request), CUT)
    assert chosen.track and chosen.track.bpm == pytest.approx(150, abs=0.2)


def test_mix_checks_and_holds_the_selected_bytes_after_picture_render(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    edit = rendered(tmp_path)
    song = recording(tmp_path, "Maker - Mix.wav", PULSES[0])
    path, _ = get_audio(tmp_path, song)
    original = path.read_bytes()
    request = RenderRequest(
        settings=REQUEST.settings,
        choices=(Choice(track_id=song),),
        mode="local",
        platform="TikTok",
        aspect="source",
        permission=True,
    )

    def swap_before_mix(value: float, message: str) -> None:
        if message.startswith("Preparing version"):
            path.write_bytes(b"different bytes")

    with pytest.raises(PublicProblem, match="confirm permission"):
        editing.render_batch(tmp_path, edit.clip_id, request, swap_before_mix)
    path.write_bytes(original)

    def check_mix(args: list[str], timeout: float) -> bytes:
        if str(path) in args and sys.platform == "win32":
            with pytest.raises(PermissionError), path.open("r+b"):
                pytest.fail("The selected recording became writable before FFmpeg opened it")
        return run(args, timeout)

    monkeypatch.setattr(editing, "run", check_mix)
    (mixed,) = editing.render_batch(tmp_path, edit.clip_id, request, lambda _v, _m: None)
    assert mixed != edit.id
    with path.open("r+b") as released:
        assert released.read() == original


def test_newer_result_is_never_replaced(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Another refresh or import may finish while this one is still analyzing."""
    initialize(tmp_path)
    song = recording(tmp_path, "Maker - Race.wav", Pulses("race", 120, grid(120, 0.5)))
    make_earlier(tmp_path, song)
    newer = '{"saved": "by another process"}'

    def overtaken(samples: Signal) -> AudioAnalysis:
        with database(tmp_path) as db:
            db.execute("UPDATE local_music SET analysis=?", (newer,))
        return analyze_audio(samples)

    monkeypatch.setattr("videoeditor.library.analyze_audio", overtaken)
    refresh_analysis(tmp_path, song)
    with database(tmp_path) as db:
        assert db.execute("SELECT analysis FROM local_music").fetchone()[0] == newer


def test_only_a_changed_tempo_makes_a_new_revision(tmp_path: Path) -> None:
    """Shared copies carry the tempo as a tag. The rest of the library is not published again."""
    initialize(tmp_path)
    changed, same = (
        recording(tmp_path, f"Maker - {n}.wav", Pulses(str(n), 120, grid(120, 0.5 + n / 9)))
        for n in range(2)
    )
    for song in (changed, same):
        make_earlier(tmp_path, song)
    with database(tmp_path) as db:
        db.execute("UPDATE local_music SET updated='2026-01-01'")
        db.execute(
            "UPDATE local_music SET analysis=json_set(analysis,'$.bpm',120.0) WHERE song_id=?",
            (same,),
        )
    assert refresh_analyses(tmp_path, lambda: False) == 2
    with database(tmp_path) as db:
        updated = dict(db.execute("SELECT song_id,updated FROM local_music").fetchall())
    assert updated[same] == "2026-01-01" < updated[changed]


def test_library_scan_refreshes_before_it_publishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The shared copy gets the checked tempo, not the earlier one."""
    monkeypatch.setenv("VIDEOEDITOR_MUSIC_LIBRARY", "on")
    monkeypatch.setenv("VIDEOEDITOR_MUSICBRAINZ", "off")
    initialize(tmp_path)
    song = recording(tmp_path, "Maker - Scan.wav", Pulses("scan", 120, grid(120, 0.5)))
    make_earlier(tmp_path, song)
    collection.scan(tmp_path, Lock(), datetime.now(UTC), lambda: False)
    path, analysis = get_audio(tmp_path, song)
    assert analysis.analysis_version == ANALYSIS_VERSION
    assert path.is_relative_to(shared.library(tmp_path)) and MediaFile(path).bpm == 120


def test_better_encoding_is_refreshed(tmp_path: Path) -> None:
    """A shared copy made from a better file has its own saved analysis."""
    initialize(tmp_path)
    song = recording(tmp_path, "Maker - Copy.wav", Pulses("copy", 120, grid(120, 0.5)))
    _, current = get_audio(tmp_path, song)
    earlier = AudioAnalysis.model_validate_json(make_earlier(tmp_path, song))
    with database(tmp_path) as db:
        db.execute(
            "UPDATE local_music SET updated='2026-01-01',analysis=?", (current.model_dump_json(),)
        )
        path = Path(db.execute("SELECT path FROM local_music").fetchone()[0])
        copy = shared.Publication(
            source=path.stem,
            file="Maker/Copy.wav",
            sha256=path.stem,
            cover=None,
            title="Copy",
            artist="Maker",
            album=None,
            genres=("Rock",),
            release_id=None,
            recording_id=None,
            analysis=earlier,
        )
        db.execute(
            """INSERT INTO music_publications(digest,preferred,publication,state,updated)
               VALUES(?,?,?,'ready','2026-01-01')""",
            (path.stem, path.name, copy.model_dump_json()),
        )
    assert [refresh_analyses(tmp_path, lambda: False) for _ in range(2)] == [1, 0]
    with database(tmp_path) as db:
        text = db.execute("SELECT publication FROM music_publications").fetchone()[0]
        assert db.execute("SELECT updated FROM local_music").fetchone()[0] > "2026-01-01"
    after = shared.Publication.model_validate_json(text)
    assert after.analysis and after.analysis.analysis_version == ANALYSIS_VERSION
    assert after.analysis.bpm == pytest.approx(120, abs=0.2)
    assert after.model_copy(update={"analysis": earlier}) == copy
    # Without the better file, the original's own result is still saved once.
    make_earlier(tmp_path, song)
    with database(tmp_path) as db:
        db.execute(
            "UPDATE music_publications SET preferred=?,publication=?",
            ("0" * 64 + ".wav", copy.model_dump_json()),
        )
    with pytest.raises(Problem, match="Restore the local media file"):
        refresh_analysis(tmp_path, song)
    with database(tmp_path) as db:
        text = db.execute("SELECT analysis FROM local_music").fetchone()[0]
    assert AudioAnalysis.model_validate_json(text) == current


def test_favorites_follow_a_renamed_song(tmp_path: Path) -> None:
    initialize(tmp_path)
    song = recording(tmp_path, "Maker - Before.wav", Pulses("rename", 120, grid(120, 0.5)))
    save_preferences(tmp_path, PREFERENCES.model_copy(update={"favorites": (song,)}))
    renamed = retag(tmp_path, song, Song(title="After", artist="Maker"))
    assert renamed != song and preferences(tmp_path).favorites == (renamed,)


def test_unknown_facts_are_named_without_points() -> None:
    """Metadata-only songs say what nobody measured. Naming it never changes the total."""

    def named(song: Track, prefs: Preferences = PREFERENCES) -> set[str]:
        factors = score(song, CLIP, REQUEST, CUT, prefs, set(), set()).factors
        return {factor.reason for factor in factors if factor.points == 0}

    bare = track("bare", duration=None)
    assert named(bare, PREFERENCES.model_copy(update={"languages": ("English",)})) == {
        "No local recording · tempo unknown · energy unknown",
        "Length unknown · check that it covers the edit",
        "No chart position or popularity reported",
        "No known style listed",
        "Language not listed",
    }
    listed = track("listed", bpm=128, energy=0.7, genres=("Rock",))
    assert "No local recording · listed tempo not checked · listed energy not checked" in named(
        listed
    )
    played = track("played", genres=("Rock",), **MEASURED)
    assert named(played) == {"No chart position or popularity reported"}
    loose = track("loose", genres=("Rock",), **{**MEASURED, "bpm": None})
    assert "No steady beat found in the recording" in named(loose)
    earlier = track("earlier", genres=("Rock",), analysis_state="earlier", **MEASURED)
    assert total(earlier) < total(track("earlier", genres=("Rock",), **MEASURED))


def test_saved_recommendations(tmp_path: Path) -> None:
    """Real storage and a real local file give the same five until one of them is exported."""
    initialize(tmp_path)
    names = [f"Listing {number}" for number in range(6)]
    listings = [
        Entry(
            song=Song(title=name, artist=f"Maker {name}", genres=("Rock",), duration=60),
            listing=Listing(platform="TikTok" if name == names[0] else "Chart", url=None, rank=n),
        )
        for n, name in enumerate(names, 1)
    ]
    import_entries(tmp_path, listings)
    source = tmp_path / "Maker pulse - Ticks.wav"
    with wave.open(str(source), "wb") as output:
        output.setparams((1, 2, RATE, 0, "NONE", ""))
        ticks = render(Pulses("local", 128, grid(128, 0.5, 30), duration=30))
        output.writeframes((ticks * 32000).astype("<i2").tobytes())
    index_audio(tmp_path, stage_audio(tmp_path, source.name, [source.read_bytes()]), None, None)
    saved = next(song for song in catalog(tmp_path) if song.local)
    assert saved.bpm == pytest.approx(128, abs=0.2)
    assert saved.analysis_summary and saved.analysis_summary.startswith(
        f"{len(grid(128, 0.5, 30))} beats"
    )

    first = recommendations(tmp_path, CLIP, REQUEST)
    assert len(first.matches) == 5 and recommendations(tmp_path, CLIP, REQUEST) == first
    assert next(m.platform for m in first.matches if m.track.title == names[0]) == "TikTok"
    top = first.matches[0].track
    yesterday = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    with database(tmp_path) as db:
        db.execute(
            "INSERT INTO edits VALUES(?,?,?,?,?)", (key("edit"), CLIP.id, top.id, "{}", yesterday)
        )
    after = recommendations(tmp_path, CLIP, REQUEST)
    assert top.id not in {match.track.id for match in after.matches}
    assert len(after.matches) == 5
