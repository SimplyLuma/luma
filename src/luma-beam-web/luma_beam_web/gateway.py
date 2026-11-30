# SPDX-License-Identifier: MPL-2.0
"""WebRTC gateway: one encoded source, fanned out to a webrtcbin per receiver.

Sources (README, Media):
  probe            a live test picture whose top band encodes the wall clock in ms,
                   for latency measurement, plus a quiet tone
  test             videotestsrc and audiotestsrc
  pipewire:FD:NODE a PipeWire screencast node (portal fd or -1 for the default remote)
  rtp:VPORT[:APORT] H.264 RTP (and Opus RTP) on 127.0.0.1 from the Beam pipeline;
                   no re-encode
"""

from __future__ import annotations

import time

import gi

gi.require_version("Gst", "1.0")
gi.require_version("GstSdp", "1.0")
gi.require_version("GstWebRTC", "1.0")
from gi.repository import GLib, Gst, GstSdp, GstWebRTC  # noqa: E402

VIDEO_PT, AUDIO_PT = 96, 97
PROBE_W, PROBE_H, PROBE_BITS = 320, 180, 32

# encoder element -> (pipeline fragment after raw I420 video, RTP encoding name)
ENCODERS = {
    "vah264lpenc": ("vah264lpenc key-int-max={gop} bitrate={kbps} rate-control=cbr ! video/x-h264,profile=constrained-baseline"
                    " ! h264parse ! rtph264pay config-interval=-1 aggregate-mode=zero-latency", "H264"),
    "vah264enc": ("vah264enc key-int-max={gop} bitrate={kbps} rate-control=cbr b-frames=0 ! video/x-h264,profile=constrained-baseline"
                  " ! h264parse ! rtph264pay config-interval=-1 aggregate-mode=zero-latency", "H264"),
    "x264enc": ("x264enc tune=zerolatency speed-preset=ultrafast key-int-max={gop} bitrate={kbps}"
                " ! video/x-h264,profile=constrained-baseline ! h264parse"
                " ! rtph264pay config-interval=-1 aggregate-mode=zero-latency", "H264"),
    "openh264enc": ("openh264enc complexity=low rate-control=bitrate bitrate={bps} gop-size={gop} usage-type=screen"
                    " ! video/x-h264,profile=constrained-baseline ! h264parse"
                    " ! rtph264pay config-interval=-1 aggregate-mode=zero-latency", "H264"),
    "vp8enc": ("vp8enc deadline=1 cpu-used=8 end-usage=cbr target-bitrate={bps} keyframe-max-dist={gop}"
               " lag-in-frames=0 error-resilient=partitions threads=4 ! rtpvp8pay picture-id-mode=15-bit", "VP8"),
}
# Browsers decode H.264 everywhere (Safari and Fire TV's WebView included); VP8 is the
# fallback when no H.264 encoder is installed.
ENCODER_ORDER = ("vah264lpenc", "vah264enc", "x264enc", "openh264enc", "vp8enc")

# HLS for receivers without WebRTC (the Roku channel): H.264 in MPEG-TS, 1 s segments,
# so a GOP of one second; AAC audio when an AAC encoder is installed.
HLS_H264 = {
    "vah264lpenc": "vah264lpenc key-int-max={fps} bitrate={kbps} rate-control=cbr",
    "vah264enc": "vah264enc key-int-max={fps} bitrate={kbps} rate-control=cbr b-frames=0",
    "x264enc": "x264enc tune=zerolatency speed-preset=veryfast key-int-max={fps} bitrate={kbps}",
    "openh264enc": "openh264enc complexity=low rate-control=bitrate bitrate={bps} gop-size={fps}",
}
HLS_AAC = {
    "fdkaacenc": "fdkaacenc bitrate=128000",
    "avenc_aac": "avenc_aac bitrate=128000",
    "voaacenc": "voaacenc bitrate=128000",
}


def init() -> None:
    Gst.init(None)


def pick_encoder(preferred: str | None = None) -> str:
    names = (preferred,) if preferred else ENCODER_ORDER
    for name in names:
        if name in ENCODERS and Gst.ElementFactory.find(name):
            return name
    raise RuntimeError(f"no usable video encoder (tried {', '.join(names)})")


def probe_frame(ms: int) -> bytes:
    """A GRAY8 frame whose top third carries `ms` as 32 black/white bars, MSB first."""
    width = PROBE_W // PROBE_BITS
    row = b"".join((b"\xff" if (ms >> (PROBE_BITS - 1 - i)) & 1 else b"\x00") * width for i in range(PROBE_BITS))
    band = PROBE_H // 3
    moving = bytes(((x + ms // 8) & 0xFF) for x in range(PROBE_W))  # some motion for the encoder
    return row * band + b"\x80" * (PROBE_W * band) + moving * (PROBE_H - 2 * band)


def first_available(table: dict) -> str | None:
    return next((name for name in table if Gst.ElementFactory.find(name)), None)


def hls_description(directory: str, fps: int, kbps: int, raw: bool) -> str:
    """The HLS branch: from raw tees `rawv`/`rawa` (encoded sources) or from the
    parsed H.264 tee `h264` (rtp: source, video only)."""
    sink = (f"hlssink2 name=hls target-duration=1 playlist-length=4 max-files=10 "
            f"location={directory}/segment%05d.ts playlist-location={directory}/index.m3u8")
    if not raw:
        return f"{sink} h264. ! queue max-size-time=2000000000 leaky=downstream ! hls.video"
    encoder = first_available(HLS_H264)
    if encoder is None:
        raise RuntimeError("HLS needs an H.264 encoder (VA-API, x264 or OpenH264)")
    video = HLS_H264[encoder].format(fps=fps, kbps=kbps, bps=kbps * 1000)
    out = (f"{sink} rawv. ! queue max-size-buffers=4 leaky=downstream ! {video} ! video/x-h264,profile=main"
           " ! h264parse ! hls.video")
    aac = first_available(HLS_AAC)
    if aac:
        out += f" rawa. ! queue max-size-time=500000000 leaky=downstream ! {HLS_AAC[aac]} ! aacparse ! hls.audio"
    return out


def source_description(source: str, encoder: str, width: int, height: int, fps: int, kbps: int,
                       hls_dir: str | None = None) -> tuple[str, str]:
    """(pipeline description ending in tees `vtee` and `atee`, video encoding name)."""
    gop = fps * 2
    raw_tail = (f"videoconvert ! videoscale ! video/x-raw,format=I420,width={width},height={height},framerate={fps}/1"
                " ! tee name=rawv allow-not-linked=true rawv. ! queue max-size-buffers=2 leaky=downstream ! ")
    audio = "audiotestsrc is-live=true wave=sine freq=440 volume=0.05"
    if source == "probe":
        video = (f"appsrc name=probe is-live=true format=time do-timestamp=true "
                 f"caps=video/x-raw,format=GRAY8,width={PROBE_W},height={PROBE_H},framerate={fps}/1 ! " + raw_tail)
    elif source == "test":
        video = f"videotestsrc is-live=true pattern=ball ! timeoverlay ! " + raw_tail
    elif source.startswith("pipewire:"):
        _, fd, node = (source.split(":") + ["", ""])[:3]
        props = f"path={node} " if node else ""
        props += f"fd={int(fd)} " if fd and int(fd) >= 0 else ""
        video = f"pipewiresrc {props}do-timestamp=true keepalive-time=1000 ! " + raw_tail
        audio = "audiotestsrc is-live=true wave=silence"
    elif source.startswith("rtp:"):
        ports = source.split(":")[1:]
        vport, aport = int(ports[0]), int(ports[1]) if len(ports) > 1 else 0
        video = (f"udpsrc address=127.0.0.1 port={vport} caps=application/x-rtp,media=video,clock-rate=90000,"
                 f"encoding-name=H264 ! rtpjitterbuffer latency=10 ! rtph264depay ! h264parse ! "
                 f"tee name=h264 allow-not-linked=true h264. ! queue ! rtph264pay config-interval=-1 aggregate-mode=zero-latency pt={VIDEO_PT} ! "
                 f"application/x-rtp,media=video,encoding-name=H264,payload={VIDEO_PT} ! tee name=vtee allow-not-linked=true")
        if aport:
            audio_desc = (f"udpsrc address=127.0.0.1 port={aport} caps=application/x-rtp,media=audio,clock-rate=48000,"
                          f"encoding-name=OPUS ! rtpjitterbuffer latency=10 ! rtpopusdepay ! rtpopuspay pt={AUDIO_PT} ! "
                          f"application/x-rtp,media=audio,encoding-name=OPUS,payload={AUDIO_PT} ! tee name=atee allow-not-linked=true")
        else:
            audio_desc = (f"audiotestsrc is-live=true wave=silence ! audioconvert ! audioresample ! opusenc ! "
                          f"rtpopuspay pt={AUDIO_PT} ! application/x-rtp,media=audio,encoding-name=OPUS,payload={AUDIO_PT}"
                          " ! tee name=atee allow-not-linked=true")
        hls = f" {hls_description(hls_dir, fps, kbps, raw=False)}" if hls_dir else ""
        return f"{video} {audio_desc}{hls}", "H264"
    else:
        raise ValueError(f"unknown source {source!r}")
    fragment, encoding = ENCODERS[encoder]
    fragment = fragment.format(gop=gop, kbps=kbps, bps=kbps * 1000)
    video += (f"{fragment} pt={VIDEO_PT} ! application/x-rtp,media=video,encoding-name={encoding},payload={VIDEO_PT}"
              " ! tee name=vtee allow-not-linked=true")
    audio += (" ! audioconvert ! audioresample ! audio/x-raw,rate=48000,channels=2 ! tee name=rawa allow-not-linked=true"
              f" rawa. ! queue ! opusenc frame-size=10 bitrate=96000 ! rtpopuspay pt={AUDIO_PT}"
              f" ! application/x-rtp,media=audio,encoding-name=OPUS,payload={AUDIO_PT} ! tee name=atee allow-not-linked=true")
    hls = f" {hls_description(hls_dir, fps, kbps, raw=True)}" if hls_dir else ""
    return f"{video} {audio}{hls}", encoding


class Receiver:
    """One browser's webrtcbin branch."""

    def __init__(self, gateway: "Gateway", peer):
        self.gateway, self.peer = gateway, peer
        self.channel = None
        self.elements = []
        self.tee_pads = []
        pipeline = gateway.pipeline
        self.webrtc = Gst.ElementFactory.make("webrtcbin", None)
        self.webrtc.set_property("bundle-policy", GstWebRTC.WebRTCBundlePolicy.MAX_BUNDLE)
        self.webrtc.set_property("latency", 0)
        pipeline.add(self.webrtc)
        self.elements.append(self.webrtc)
        for tee_name in ("vtee", "atee"):
            tee = pipeline.get_by_name(tee_name)
            queue = Gst.ElementFactory.make("queue", None)
            # RTP packets, not frames: a frame is a burst of packets, so bound by time.
            queue.set_property("max-size-buffers", 0)
            queue.set_property("max-size-bytes", 0)
            queue.set_property("max-size-time", 200 * Gst.MSECOND)
            queue.set_property("leaky", 2)
            pipeline.add(queue)
            self.elements.append(queue)
            tee_pad = tee.request_pad_simple("src_%u")
            tee_pad.link(queue.get_static_pad("sink"))
            self.tee_pads.append((tee, tee_pad))
            queue.link(self.webrtc)
        self.webrtc.connect("on-negotiation-needed", self._negotiate)
        self.webrtc.connect("on-ice-candidate", self._local_candidate)
        for element in self.elements:
            element.sync_state_with_parent()
        for index in range(2):
            transceiver = self.webrtc.emit("get-transceiver", index)
            if transceiver is not None:
                transceiver.set_property("direction", GstWebRTC.WebRTCRTPTransceiverDirection.SENDONLY)
        options = Gst.Structure.new_from_string("options,ordered=true")
        self.channel = self.webrtc.emit("create-data-channel", "input", options)
        if self.channel is not None:
            self.channel.connect("on-message-string", lambda _ch, text: gateway.on_input(self, text))

    def _negotiate(self, _element) -> None:
        promise = Gst.Promise.new_with_change_func(self._offer_created, None)
        self.webrtc.emit("create-offer", None, promise)

    def _offer_created(self, promise, _data) -> None:
        promise.wait()
        reply = promise.get_reply()
        offer = reply.get_value("offer")
        self.webrtc.emit("set-local-description", offer, Gst.Promise.new())
        sdp = offer.sdp.as_text()
        GLib.idle_add(lambda: (self.peer.send_offer(sdp), False)[1])

    def _local_candidate(self, _element, mline, candidate) -> None:
        GLib.idle_add(lambda: (self.peer.state == "approved" and self.peer.send_ice(mline, candidate), False)[1])

    def set_answer(self, sdp_text: str) -> None:
        result, sdp = GstSdp.SDPMessage.new_from_text(sdp_text)
        if result != GstSdp.SDPResult.OK:
            raise ValueError("bad answer SDP")
        answer = GstWebRTC.WebRTCSessionDescription.new(GstWebRTC.WebRTCSDPType.ANSWER, sdp)
        self.webrtc.emit("set-remote-description", answer, Gst.Promise.new())

    def add_candidate(self, mline: int, candidate: str) -> None:
        if candidate:
            self.webrtc.emit("add-ice-candidate", mline, candidate)

    def send_string(self, text: str) -> None:
        if self.channel is not None:
            self.channel.emit("send-string", text)

    def remove(self) -> None:
        pipeline = self.gateway.pipeline
        for tee, pad in self.tee_pads:
            peer = pad.get_peer()
            if peer is not None:
                pad.unlink(peer)
            tee.release_request_pad(pad)
        for element in self.elements:
            element.set_state(Gst.State.NULL)
            pipeline.remove(element)
        self.elements = []


class Gateway:
    def __init__(self, source: str = "probe", encoder: str | None = None, width: int = 1280, height: int = 720,
                 fps: int = 30, kbps: int = 6000, on_input=None, on_error=None, hls_dir: str | None = None):
        self.source = source
        self.hls_dir = hls_dir
        self.encoder = None if source.startswith("rtp:") else pick_encoder(encoder)
        description, self.encoding = source_description(source, self.encoder or "", width, height, fps, kbps, hls_dir)
        self.pipeline = Gst.parse_launch(description)
        self.receivers: dict[str, Receiver] = {}
        self.forward_input = on_input or (lambda receiver, event: None)
        self.on_error = on_error or (lambda message: None)
        self._probe_timer = 0
        self.fps = fps
        bus = self.pipeline.get_bus()
        bus.add_signal_watch()
        bus.connect("message::error", self._bus_error)

    def _bus_error(self, _bus, message) -> None:
        error, debug = message.parse_error()
        # An error inside one receiver's webrtcbin (an SCTP association dropped as the
        # browser left) ends that receiver only.
        element = message.src
        while element is not None:
            factory = element.get_factory() if isinstance(element, Gst.Element) else None
            if factory is not None and factory.get_name() == "webrtcbin":
                for receiver in list(self.receivers.values()):
                    if element == receiver.webrtc and receiver.peer.state != "closed":
                        receiver.peer.close("network")
                return  # a receiver already removed: nothing left to end
            element = element.get_parent()
        self.on_error(f"{error.message} ({debug})")

    def start(self) -> None:
        self.pipeline.set_state(Gst.State.PLAYING)
        if self.source == "probe":
            appsrc = self.pipeline.get_by_name("probe")
            self._probe_timer = GLib.timeout_add(max(1, 1000 // self.fps), self._push_probe, appsrc)

    def _push_probe(self, appsrc) -> bool:
        ms = int(time.time() * 1000) & 0xFFFFFFFF
        appsrc.emit("push-buffer", Gst.Buffer.new_wrapped(probe_frame(ms)))
        return True

    def stop(self) -> None:
        if self._probe_timer:
            GLib.source_remove(self._probe_timer)
            self._probe_timer = 0
        for receiver in list(self.receivers.values()):
            receiver.remove()
        self.receivers.clear()
        self.pipeline.set_state(Gst.State.NULL)

    # Peer callbacks ---------------------------------------------------------
    def add(self, peer) -> None:
        self.receivers[peer.peer_id] = Receiver(self, peer)

    def answer(self, peer, sdp: str) -> None:
        receiver = self.receivers.get(peer.peer_id)
        if receiver:
            receiver.set_answer(sdp)

    def ice(self, peer, mline: int, candidate: str) -> None:
        receiver = self.receivers.get(peer.peer_id)
        if receiver:
            receiver.add_candidate(mline, candidate)

    def remove(self, peer) -> None:
        receiver = self.receivers.pop(peer.peer_id, None)
        if receiver:
            receiver.remove()

    def on_input(self, receiver: Receiver, text: str) -> None:
        GLib.idle_add(lambda: (self.forward_input(receiver, text), False)[1])
