# SPDX-License-Identifier: Apache-2.0
"""What a camera stream is asked for and how it is turned, with real GStreamer."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src/prairie-core"))

from prairie_apps import camera_backend as backend  # noqa: E402

try:
    import gi
    gi.require_version("Gst", "1.0")
    from gi.repository import Gst
    Gst.init(None)
    HAVE_GST = all(Gst.ElementFactory.find(name) for name in ("videotestsrc", "taginject", "videoflip"))
except (ImportError, ValueError):
    HAVE_GST = False


def camera(rotation=0, location="back", known=False):
    return backend.CameraDevice("a", "A", location, rotation=rotation, rotation_known=known)


class InitialRotation(unittest.TestCase):
    def test_a_quarter_turn_is_always_ours(self):
        self.assertEqual(backend.initial_stream_rotation(camera(90)), 270)
        self.assertEqual(backend.initial_stream_rotation(camera(270)), 90)

    def test_upside_down_waits_for_the_stream(self):
        # Surface Pro 12 rear, many laptops: libcamera uses the sensor's flips.
        self.assertEqual(backend.initial_stream_rotation(camera(180)), 0)
        self.assertEqual(backend.initial_stream_rotation(camera(0)), 0)


@unittest.skipUnless(HAVE_GST, "GStreamer's test elements are not installed")
class StreamOrientation(unittest.TestCase):
    """A 4 x 2 picture, black but for its top left corner, through the flip."""

    def run_stream(self, device, orientation, mirrored=False):
        tag = f'taginject tags="image-orientation={orientation}" !' if orientation else ""
        pipeline = Gst.parse_launch(
            "appsrc name=in is-live=false format=time caps=video/x-raw,format=GRAY8,width=4,height=2,framerate=1/1 ! "
            f"{tag} videoflip name=flip ! fakesink name=out signal-handoffs=true sync=false")
        seen, tags, turned = [], [], []

        def frame(_sink, buffer, pad):
            shape = pad.get_current_caps().get_structure(0)
            width, height = shape.get_value("width"), shape.get_value("height")
            data = buffer.extract_dup(0, buffer.get_size())
            stride = len(data) // height
            seen.append((width, height, [(x, y) for y in range(height) for x in range(width)
                                         if data[y * stride + x] > 128]))

        def event(_pad, info):
            if info.get_event().type == Gst.EventType.TAG:
                found, value = info.get_event().parse_tag().get_string("image-orientation")
                if found:
                    tags.append(value)
            return Gst.PadProbeReturn.OK

        pipeline.get_by_name("out").connect("handoff", frame)
        pipeline.get_by_name("out").get_static_pad("sink").add_probe(Gst.PadProbeType.EVENT_DOWNSTREAM, event)
        backend.follow_stream_orientation(
            pipeline.get_by_name("flip"), device, lambda: mirrored, turned.append)
        source = pipeline.get_by_name("in")
        pipeline.set_state(Gst.State.PLAYING)
        for number in range(2):
            buffer = Gst.Buffer.new_wrapped(bytes([255, 0, 0, 0, 0, 0, 0, 0]))
            buffer.pts = number * Gst.SECOND
            source.emit("push-buffer", buffer)
        source.emit("end-of-stream")
        message = pipeline.get_bus().timed_pop_filtered(
            10 * Gst.SECOND, Gst.MessageType.EOS | Gst.MessageType.ERROR)
        pipeline.set_state(Gst.State.NULL)
        self.assertEqual(message.type, Gst.MessageType.EOS)
        self.assertEqual(tags, [], "a sink would turn it a second time")
        self.assertEqual(seen[0], seen[1])
        return (*seen[0], turned[-1])

    def test_upright_frames_of_a_sensor_mounted_upside_down(self):
        self.assertEqual(self.run_stream(camera(180), "rotate-0"), (4, 2, [(0, 0)], 0))

    def test_upside_down_frames_are_turned(self):
        self.assertEqual(self.run_stream(camera(180), "rotate-180"), (4, 2, [(3, 1)], 180))

    def test_quarter_turns_once(self):
        # Mounted 90 (Fairphone 6 main): 270 clockwise, the tag says the same.
        for orientation in ("rotate-270", None):
            self.assertEqual(self.run_stream(camera(90), orientation), (2, 4, [(0, 3)], 270))
        self.assertEqual(self.run_stream(camera(270), "rotate-90"), (2, 4, [(1, 0)], 90))

    def test_a_known_mount_wins_over_the_stream(self):
        # Fairphone 6 front: the kernel says 90, it is 270.
        self.assertEqual(self.run_stream(camera(270, "front", True), "rotate-270"), (2, 4, [(1, 0)], 90))

    def test_front_camera_is_mirrored_after_the_turn(self):
        self.assertEqual(self.run_stream(camera(180, "front"), "rotate-180", True), (4, 2, [(0, 1)], 180))
        self.assertEqual(self.run_stream(camera(0, "front"), "rotate-0", True), (4, 2, [(3, 0)], 0))


@unittest.skipUnless(HAVE_GST, "GStreamer is not installed")
class PixelFormat(unittest.TestCase):
    def device(self, caps):
        from unittest import mock
        from prairie_apps import camera_portal

        class Candidate:
            def get_properties(self):
                return Gst.Structure.new_from_string(
                    "p,media.class=Video/Source,node.name=n,api.libcamera.rotation=(string)180")

            def get_caps(self):
                return Gst.Caps.from_string(caps)

            def get_display_name(self):
                return "Camera"

        provider = mock.Mock()
        provider.get_devices.return_value = [Candidate()]
        with mock.patch.object(camera_portal.Gst, "DeviceProviderFactory") as factory:
            factory.get_by_name.return_value = provider
            return camera_portal.CameraPortal().devices()[0]

    def test_a_usb_camera_keeps_its_own_format(self):
        device = self.device("video/x-raw,format=YUY2,width=1280,height=720,framerate=30/1")
        self.assertEqual((device.pixel_format, device.preview_width), ("", 1280))

    def test_the_software_isp_is_asked_for_bgrx(self):
        device = self.device("video/x-raw,format={RGB,BGR,RGBx,BGRx},width=[4,1920],height=[4,1080]")
        self.assertEqual((device.pixel_format, device.preview_width, device.rotation), ("BGRx", 1280, 180))


if __name__ == "__main__":
    unittest.main()
