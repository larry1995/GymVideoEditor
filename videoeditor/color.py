"""Build a single HDR-to-SDR stage before compositing, grading or graphics."""

from typing import Literal

type Engine = Literal["libplacebo", "cpu"]


def video_filter(transfer: str | None, engine: Engine) -> str:
    """Return a complete FFmpeg filter, preserving untagged and SDR sources unchanged."""
    if transfer not in ("arib-std-b67", "smpte2084"):
        return "null"
    hlg = transfer == "arib-std-b67"
    if engine == "libplacebo":
        method = "bt.2446a" if hlg else "bt.2390"
        return (
            "libplacebo=format=yuv420p:colorspace=bt709:color_primaries=bt709:"
            f"color_trc=bt709:range=tv:tonemapping={method}:apply_dolbyvision=false"
        )
    if engine != "cpu":
        raise ValueError("Select the libplacebo or CPU tone mapper.")
    # Peak is relative to the linear working white, covering 1,000 nit HLG and 10,000 nit PQ.
    # Disable tonemap's RGB desaturation to avoid clipping even neutral camera highlights.
    white, peak, curve = (203, 1000, "hable") if hlg else (250, 10000, "mobius")
    return (
        f"zscale=t=linear:npl={white},format=gbrpf32le,zscale=p=bt709,"
        f"tonemap=tonemap={curve}:desat=0:peak={peak / white:.7f},"
        "zscale=t=bt709:p=bt709:m=bt709:r=limited:d=ordered,format=yuv420p"
    )
