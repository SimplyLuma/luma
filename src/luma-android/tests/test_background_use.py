from pathlib import Path
import runpy
import unittest

helper = runpy.run_path(str(Path(__file__).resolve().parents[1] / "bin/luma-waydroid-package-session"))

# Shapes of `dumpsys activity services` and `dumpsys media_session` (Android 13).
SERVICES = """ACTIVITY MANAGER SERVICES (dumpsys activity services)
  User 0 active services:
  * ServiceRecord{5b2c1e0 u0 com.android.bluetooth/.btservice.AdapterService}
    intent={cmp=com.android.bluetooth/.btservice.AdapterService}
    packageName=com.android.bluetooth
    isForeground=false foregroundId=0 foregroundNoti=null
  * ServiceRecord{8d1a2f u0 org.example.maps/.NavigationService}
    intent={cmp=org.example.maps/.NavigationService}
    packageName=org.example.maps
    isForeground=true foregroundId=7 types=0x00000008 foregroundNoti=Notification(channel=nav)
  * ServiceRecord{91aa0c u10 org.example.work/.SyncService}
    isForeground=true foregroundId=2
"""
MEDIA = """MEDIA SESSION SERVICE (dumpsys media_session)
  Sessions Stack - have 3 sessions:
    MediaSessionCompat org.example.radio/RadioSession (userId=0)
      ownerPid=4120, ownerUid=10123, userId=0
      package=org.example.radio
      launchIntent=null
      active=true
      flags=3
      state=PlaybackState {state=6, position=0, buffered position=0, speed=0.0, updated=1}
    paused org.example.podcast/Player (userId=0)
      package=org.example.podcast
      active=true
      state=PlaybackState {state=2, position=1000, speed=0.0, updated=1}
    old org.example.music/Player (userId=0)
      package=org.example.music
      active=false
      state=PlaybackState {state=3, position=0, speed=1.0, updated=1}
"""


class BackgroundUse(unittest.TestCase):
    def test_foreground_services_of_user_zero(self):
        self.assertEqual(helper["foreground_services"](SERVICES), ["org.example.maps"])
        self.assertEqual(helper["foreground_services"](""), [])

    def test_only_active_playing_sessions(self):
        # Buffering counts (playback without sound), paused and inactive do not.
        self.assertEqual(helper["playing_media"](MEDIA), ["org.example.radio"])
        self.assertEqual(helper["playing_media"](""), [])

    def test_a_session_request_any_signed_in_user_may_make(self):
        self.assertIn(("background-use",), helper["SESSION_REQUESTS"])


if __name__ == "__main__":
    unittest.main()
