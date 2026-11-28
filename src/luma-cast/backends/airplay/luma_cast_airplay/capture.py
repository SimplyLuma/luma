# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Luma
"""Screen capture -> CMAF fMP4 parts for the LL-HLS presentation path.

The core service captures via Mutter ScreenCast (``RecordMonitor`` /
``RecordVirtual``) and hands this backend a PipeWire node id (or a dmabuf fd).
This module builds the GStreamer pipeline that encodes that node to H.264 and
emits CMAF init + part segments into an :class:`~luma_cast_airplay.hls.LLHLSOrigin`.

On a host without Mutter ScreenCast (CI/build server) the pipeline can take a
``videotestsrc`` or a file, so the packager and origin can be exercised without
a live desktop. Hardware H.264 via VA-API (``vah264lpenc``) is preferred with a
software fallback (``openh264enc``/``x264enc``), matching ADR-034's encoding
rules.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

_LOGGER = logging.getLogger("luma-cast-airplay")


@dataclass
class EncodeParams:
    width: int = 1920
    height: int = 1080
    framerate: int = 60
    bitrate_kbps: int = 8000
    hardware: bool = True


def build_pipeline_description(
    source: str, params: EncodeParams, part_ms: int = 330
) -> str:
    """Return a gst-launch-style description feeding an fMP4 CMAF sink.

    ``source`` is a full source sub-pipeline, e.g.
    ``pipewiresrc path=42`` (live) or ``videotestsrc is-live=true`` (test).
    ``cmafmux`` + ``fragment-duration`` produces low-latency CMAF parts that the
    caller pushes into the LL-HLS origin.
    """
    encoder = (
        f"vah264lpenc bitrate={params.bitrate_kbps} "
        if params.hardware
        else f"openh264enc bitrate={params.bitrate_kbps * 1000} "
    )
    return (
        f"{source} ! "
        f"video/x-raw,framerate={params.framerate}/1 ! "
        "videoconvert ! "
        f"{encoder} ! "
        "h264parse ! "
        f"cmafmux fragment-duration={part_ms}000000 latency=true ! "
        "appsink name=cmaf emit-signals=true sync=false"
    )


class ScreenEncoder:
    """Runs the capture pipeline and pushes CMAF parts into an LLHLSOrigin."""

    def __init__(self, origin, source: str, params: Optional[EncodeParams] = None) -> None:
        self.origin = origin
        self.source = source
        self.params = params or EncodeParams()
        self._pipeline = None

    def start(self) -> None:
        import gi

        gi.require_version("Gst", "1.0")
        from gi.repository import Gst

        Gst.init(None)
        desc = build_pipeline_description(self.source, self.params)
        _LOGGER.info("Starting capture pipeline: %s", desc)
        self._pipeline = Gst.parse_launch(desc)
        appsink = self._pipeline.get_by_name("cmaf")
        appsink.connect("new-sample", self._on_sample)
        self._pipeline.set_state(Gst.State.PLAYING)

    def _on_sample(self, appsink):
        from gi.repository import Gst

        sample = appsink.emit("pull-sample")
        if sample is None:
            return Gst.FlowReturn.OK
        buf = sample.get_buffer()
        ok, mapinfo = buf.map(Gst.MapFlags.READ)
        if not ok:
            return Gst.FlowReturn.OK
        try:
            data = bytes(mapinfo.data)
        finally:
            buf.unmap(mapinfo)
        # First buffer with the moov/ftyp is the init segment.
        if not self.origin.init_segment and data[4:8] in (b"ftyp", b"styp"):
            self.origin.set_init(data)
        else:
            duration = (buf.duration / Gst.SECOND) if buf.duration != Gst.CLOCK_TIME_NONE else 0.33
            independent = b"moof" in data[:64]
            self.origin.add_part(data, round(duration, 3), independent)
        return Gst.FlowReturn.OK

    def stop(self) -> None:
        if self._pipeline is not None:
            from gi.repository import Gst

            self._pipeline.set_state(Gst.State.NULL)
