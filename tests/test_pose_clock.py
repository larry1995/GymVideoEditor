"""Check that the MediaPipe input clock follows displayed frames, independent of early audio."""

from pathlib import Path

import numpy as np
import pytest

from videoeditor import media, pose

from .test_camera_clocks import camera


@pytest.mark.parametrize(("video_delay", "audio_delay"), [(0.5, 0.0), (0.0, 0.4)])
def test_camera_tracking_origin(tmp_path: Path, video_delay: float, audio_delay: float) -> None:
    path = camera(tmp_path, video_delay, audio_delay)
    video = media.video_stream(media.probe(path))
    assert video is not None
    lights = [
        float(frame[pose.SIZE // 3 : 2 * pose.SIZE // 3].mean())
        for frame in pose.frames(path, video.index)
    ]
    assert len(lights) == 4 * pose.FPS
    assert max(lights) > 230
    expected = 1.3 + audio_delay - video_delay
    assert int(np.argmax(lights)) / pose.FPS == pytest.approx(expected, abs=1 / pose.FPS)
