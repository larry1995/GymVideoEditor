"""Build a single HDR-to-SDR stage before compositing, grading or graphics."""

import logging
from typing import Literal

from .media import Stream
from .models import PublicProblem

type Engine = Literal["libplacebo", "cpu"]
HDR_TRANSFERS = ("arib-std-b67", "smpte2084")
SDR_METADATA = ",".join(
    f"sidedata=mode=delete:type={name}"
    for name in (
        "MASTERING_DISPLAY_METADATA",
        "CONTENT_LIGHT_LEVEL",
        "DYNAMIC_HDR_PLUS",
        "DYNAMIC_HDR_VIVID",
        "DOVI_RPU_BUFFER",
        "DOVI_METADATA",
        "AMBIENT_VIEWING_ENVIRONMENT",
    )
)


def camera_filter(video: Stream, engine: Engine) -> str:
    """Complete missing YCbCr tags for an explicit HLG or PQ camera source under BT.2100."""
    transfer = video.color_transfer
    if transfer not in HDR_TRANSFERS:
        return "null"
    missing = (None, "unknown", "unspecified")
    tags: list[str] = []
    if video.color_primaries in missing:
        tags.append("color_primaries=bt2020")
    if video.color_space in missing:
        if not video.pix_fmt or not video.pix_fmt.startswith(("yuv", "p01", "nv12")):
            raise PublicProblem("The HDR matrix is missing. Supply a tagged YCbCr original.")
        tags.append("colorspace=bt2020nc")
    if not tags:
        return video_filter(transfer, engine)
    logging.getLogger(__name__).warning(
        "incomplete_hdr_camera_tags", extra={"transfer": transfer, "bt2100_tags": tuple(tags)}
    )
    return "setparams=" + ":".join(tags) + "," + video_filter(transfer, engine)


def video_filter(transfer: str | None, engine: Engine) -> str:
    """Return a complete FFmpeg filter, preserving untagged and SDR sources unchanged."""
    if transfer not in HDR_TRANSFERS:
        return "null"
    hlg = transfer == "arib-std-b67"
    if engine == "libplacebo":
        method = "bt.2446a" if hlg else "bt.2390"
        return (
            "libplacebo=format=yuv420p:colorspace=bt709:color_primaries=bt709:"
            f"color_trc=bt709:range=tv:tonemapping={method}:apply_dolbyvision=false,{SDR_METADATA}"
        )
    if engine != "cpu":
        raise ValueError("Select the libplacebo or CPU tone mapper.")
    # Peak is relative to the linear working white, covering 1,000 nit HLG and 10,000 nit PQ.
    # Disable tonemap's RGB desaturation to avoid clipping even neutral camera highlights.
    white, peak, curve = (203, 1000, "hable") if hlg else (250, 10000, "mobius")
    return (
        f"zscale=t=linear:npl={white},format=gbrpf32le,zscale=p=bt709,"
        f"tonemap=tonemap={curve}:desat=0:peak={peak / white:.7f},"
        f"zscale=t=bt709:p=bt709:m=bt709:r=limited:d=ordered,format=yuv420p,{SDR_METADATA}"
    )
