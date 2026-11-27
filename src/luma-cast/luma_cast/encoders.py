# SPDX-License-Identifier: MPL-2.0
"""Which video and audio encoders this machine can run, and how to configure them.

Order of preference (docs/architecture/luma-cast-backends.md section 6):
hardware first, then the cheapest software encoder the receiver accepts.
Availability is probed once by instantiating the element and running a
one-frame encode, because GStreamer's VA plugin can register an element the
driver later refuses.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gst

THREADS = max(1, min(os.cpu_count() or 2, 8))


@dataclass(frozen=True)
class VideoEncoder:
    codec: str          # h264 | av1 | vp9 | vp8
    element: str
    hardware: bool
    parser: str | None  # element after the encoder
    caps: str           # caps after the parser
    upload: str         # what feeds it from system-memory or GL NV12

    def describe(self, width: int, height: int, fps: int, bitrate: int, keyframe_ms: int) -> str:
        kbps = max(200, bitrate // 1000)
        gop = max(1, fps * keyframe_ms // 1000)
        e = self.element
        if e in ("vah264lpenc", "vah264enc"):
            props = f"rate-control=cbr bitrate={kbps} key-int-max={gop} b-frames=0 target-usage=7 cabac=false"
        elif e in ("vaav1enc", "vaav1lpenc"):
            props = f"rate-control=cbr bitrate={kbps} key-int-max={gop} target-usage=7"
        elif e in ("vavp9enc", "vavp9lpenc"):
            props = f"rate-control=cbr bitrate={kbps} key-int-max={gop} target-usage=7"
        elif e == "vp8enc":
            props = (f"deadline=1 cpu-used=12 end-usage=cbr target-bitrate={bitrate} "
                     f"keyframe-max-dist={gop} lag-in-frames=0 threads={THREADS} error-resilient=partitions "
                     "buffer-initial-size=100 buffer-optimal-size=120 buffer-size=150 "
                     "max-intra-bitrate=300 static-threshold=100 undershoot=95 min-quantizer=4 max-quantizer=56")
        elif e == "vp9enc":
            props = (f"deadline=1 cpu-used=8 end-usage=cbr target-bitrate={bitrate} "
                     f"keyframe-max-dist={gop} lag-in-frames=0 threads={THREADS} row-mt=true tile-columns=2 "
                     "error-resilient=default buffer-initial-size=100 buffer-optimal-size=120 buffer-size=150")
        elif e == "openh264enc":
            props = (f"usage-type=screen rate-control=bitrate bitrate={bitrate} gop-size={gop} "
                     f"complexity=low multi-thread={THREADS} slice-mode=auto background-detection=false "
                     "enable-frame-skip=true")
        elif e == "svtav1enc":
            props = f"preset=12 target-bitrate={kbps} intra-period-length={gop} maximum-buffer-size=150"
        else:
            props = ""
        chain = f"{self.upload} ! {e} name=encoder {props}"
        if self.parser:
            chain += f" ! {self.parser}"
        return f"{chain} ! {self.caps}"

    def bitrate_property(self) -> tuple[str, int]:
        """(property name, divisor from bits per second)."""
        if self.element.startswith("va") or self.element == "svtav1enc":
            return ("target-bitrate" if self.element == "svtav1enc" else "bitrate", 1000)
        if self.element in ("vp8enc", "vp9enc"):
            return ("target-bitrate", 1)
        return ("bitrate", 1)


_SYSMEM_NV12 = "videoconvert n-threads=%d ! video/x-raw,format=I420" % THREADS
_VA_UPLOAD = "vapostproc ! video/x-raw(memory:VAMemory),format=NV12"

CANDIDATES = [
    VideoEncoder("av1", "vaav1enc", True, "av1parse", "video/x-av1,stream-format=obu-stream,alignment=tu", _VA_UPLOAD),
    VideoEncoder("av1", "vaav1lpenc", True, "av1parse", "video/x-av1,stream-format=obu-stream,alignment=tu", _VA_UPLOAD),
    VideoEncoder("h264", "vah264lpenc", True, "h264parse config-interval=-1",
                 "video/x-h264,stream-format=byte-stream,alignment=au", _VA_UPLOAD),
    VideoEncoder("h264", "vah264enc", True, "h264parse config-interval=-1",
                 "video/x-h264,stream-format=byte-stream,alignment=au", _VA_UPLOAD),
    VideoEncoder("vp9", "vavp9lpenc", True, None, "video/x-vp9", _VA_UPLOAD),
    VideoEncoder("vp9", "vavp9enc", True, None, "video/x-vp9", _VA_UPLOAD),
    VideoEncoder("vp8", "vp8enc", False, None, "video/x-vp8", _SYSMEM_NV12),
    VideoEncoder("h264", "openh264enc", False, "h264parse config-interval=-1",
                 "video/x-h264,stream-format=byte-stream,alignment=au,profile=constrained-baseline",
                 _SYSMEM_NV12),
    VideoEncoder("vp9", "vp9enc", False, None, "video/x-vp9", _SYSMEM_NV12),
    VideoEncoder("av1", "svtav1enc", False, "av1parse", "video/x-av1,stream-format=obu-stream,alignment=tu",
                 _SYSMEM_NV12),
]

_probe_cache: dict[str, bool] = {}
_probe_reason: dict[str, str] = {}
PROBE_TIMEOUT_S = 8

# What the last choose() considered, for the journal (Luma Vitals): see journal.encoder_chosen.
last_choice: dict = {}


def _probe_description(encoder: VideoEncoder) -> str:
    return (f"videotestsrc num-buffers=2 ! video/x-raw,width=640,height=360,framerate=30/1 ! "
            f"{encoder.describe(640, 360, 30, 1_000_000, 1000)} ! fakesink")


def _probe_here(description: str) -> bool:
    Gst.init(None)  # the probe runs in a fresh child process
    pipeline = Gst.parse_launch(description)
    pipeline.set_state(Gst.State.PLAYING)
    message = pipeline.get_bus().timed_pop_filtered(5 * Gst.SECOND, Gst.MessageType.EOS | Gst.MessageType.ERROR)
    ok = message is not None and message.type == Gst.MessageType.EOS
    pipeline.set_state(Gst.State.NULL)
    return ok


def _works(encoder: VideoEncoder) -> bool:
    """Whether the element really encodes on this machine.

    The trial encode runs in a child process: a driver or encoder library that
    aborts or hangs (SVT-AV1 aborting on a failed allocation, a wedged VA driver)
    must never take the service's main loop with it.
    """
    if encoder.element in _probe_cache:
        return _probe_cache[encoder.element]
    ok = False
    Gst.init(None)  # idempotent; without it every element looks "not installed"
    if Gst.ElementFactory.find(encoder.element) is None:
        reason = "element not installed" + (" (VA-API plugin or driver missing)" if encoder.hardware else "")
    else:
        import subprocess
        import sys
        try:
            child = subprocess.run(
                [sys.executable, "-c", "import sys; from luma_cast import encoders; "
                                       "sys.exit(0 if encoders._probe_here(sys.argv[1]) else 1)",
                 _probe_description(encoder)],
                env=dict(os.environ, PYTHONPATH=os.pathsep.join(
                    filter(None, [os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                  os.environ.get("PYTHONPATH", "")]))),
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                timeout=PROBE_TIMEOUT_S, close_fds=True)
            ok = child.returncode == 0
            if ok:
                reason = "trial encode succeeded"
            else:
                detail = next((line.strip() for line in child.stderr.decode("utf-8", "replace").splitlines()
                               if line.strip() and "Warning" not in line), "")
                reason = f"trial encode failed (exit {child.returncode}{': ' + detail[:160] if detail else ''})"
        except subprocess.TimeoutExpired:
            reason = f"trial encode hung for {PROBE_TIMEOUT_S} s"
        except OSError as error:
            reason = f"could not run the trial encode: {error}"
    print(f"luma-cast: encoder {encoder.element}: {'works' if ok else 'unavailable'} ({reason})", flush=True)
    _probe_cache[encoder.element] = ok
    _probe_reason[encoder.element] = reason
    return ok


def available(allow_hardware: bool = True) -> list[VideoEncoder]:
    return [e for e in CANDIDATES if (allow_hardware or not e.hardware) and _works(e)]


def choose(receiver_codecs: list[str], allow_hardware: bool = True) -> VideoEncoder | None:
    """Best working encoder for what the receiver accepts.

    Hardware beats software; among hardware encoders the receiver's order decides;
    among software encoders the cheaper one wins (VP8, then OpenH264, then VP9,
    then AV1), whatever the receiver's order. Candidates are probed lazily in
    that order and probing stops at the first that works, so an expensive
    encoder is never even loaded when a better one is there.
    """
    accepted = [c for c in receiver_codecs if c in ("h264", "av1", "vp9", "vp8")]
    tried: list[dict] = []
    last_choice.clear()
    last_choice.update({"receiver-codecs": list(receiver_codecs), "hardware-allowed": bool(allow_hardware),
                        "tried": tried, "chosen": "", "hardware": False, "reason": ""})
    if not accepted:
        last_choice["reason"] = "the receiver accepts no codec Luma can encode"
        return None
    if allow_hardware:
        hardware = sorted((e for e in CANDIDATES if e.hardware and e.codec in accepted),
                          key=lambda e: (accepted.index(e.codec), CANDIDATES.index(e)))
        for encoder in hardware:
            works = _works(encoder)
            tried.append({"element": encoder.element, "works": works, "reason": _probe_reason.get(encoder.element, "")})
            if works:
                last_choice.update(chosen=encoder.element, codec=encoder.codec, hardware=True,
                                   reason=f"hardware {encoder.codec.upper()} encoder works and the receiver accepts it")
                return encoder
    for encoder in CANDIDATES:
        if not encoder.hardware and encoder.codec in accepted:
            works = _works(encoder)
            tried.append({"element": encoder.element, "works": works, "reason": _probe_reason.get(encoder.element, "")})
            if works:
                why = ("hardware encoding is turned off in settings" if not allow_hardware
                       else "no hardware encoder for the receiver's codecs works on this computer")
                last_choice.update(chosen=encoder.element, codec=encoder.codec, hardware=False,
                                   reason=f"software fallback: {why}")
                return encoder
    last_choice["reason"] = "no encoder for the receiver's codecs works on this computer"
    return None


def describe_choice(choice: dict | None = None) -> str:
    """One readable sentence for the journal, e.g. for Nick's owner test."""
    choice = choice if choice is not None else last_choice
    skipped = "; ".join(f"{t['element']}: {t['reason']}" for t in choice.get("tried", []) if not t.get("works"))
    text = (f"{choice.get('chosen') or 'none'} ({'hardware' if choice.get('hardware') else 'software'}): "
            f"{choice.get('reason', '')}")
    if skipped:
        text += f". Skipped: {skipped}"
    return text


def hardware_available() -> bool:
    return any(e.hardware for e in available(True))


@dataclass(frozen=True)
class AudioEncoder:
    codec: str
    chain: str


def choose_audio(receiver_codecs: list[str]) -> AudioEncoder | None:
    for codec in receiver_codecs:
        if codec == "opus" and Gst.ElementFactory.find("opusenc"):
            return AudioEncoder("opus", "audioconvert ! audioresample ! audio/x-raw,rate=48000,channels=2 ! "
                                        "opusenc name=audioencoder bitrate=128000 frame-size=10 audio-type=restricted-lowdelay "
                                        "! audio/x-opus")
        if codec == "aac" and Gst.ElementFactory.find("fdkaacenc"):
            return AudioEncoder("aac", "audioconvert ! audioresample ! audio/x-raw,rate=48000,channels=2 ! "
                                       "fdkaacenc name=audioencoder bitrate=192000 ! aacparse ! "
                                       "audio/mpeg,mpegversion=4,stream-format=raw")
        if codec == "pcm":
            return AudioEncoder("pcm", "audioconvert ! audioresample ! "
                                       "audio/x-raw,format=S16LE,rate=48000,channels=2,layout=interleaved")
    return None
