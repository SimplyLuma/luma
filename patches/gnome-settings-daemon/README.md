# gnome-settings-daemon downstream

Project Luma builds Fedora 44's `gnome-settings-daemon-50.1-1.fc44` source
package with ordered downstream patches (`scripts/packages/build-gnome-settings-daemon.sh`).
gnome-settings-daemon remains GPL-2.0-or-later AND LGPL-2.1-or-later and keeps
its upstream name and identity.

`0000-luma-fedora-spec.patch` sets the Luma release and adds the patches below.

`0001-luma-media-keys-no-volume-change-sound.patch` stops the media-keys
plugin playing `audio-volume-change` when a volume key changes the volume, for
every key variant (normal, quiet and precise). The volume still changes and
the level is still shown through GNOME Shell's `ShowOSD`, which Luma presents
as Beam. Other event sounds are unaffected. Luma removes the same sound from
the Shell's volume slider (GNOME Shell patch 0133) and disables the event in
its sound theme (`src/luma-sound-theme`). Dropping this patch restores GNOME's
key press sound.

`0002-luma-housekeeping-named-memory-notice.patch` rewrites the notice the
housekeeping plugin shows when systemd-oomd stops a unit. Upstream said
"Application Stopped … An application was using a lot of memory" whenever
the unit's app ID did not parse to an installed desktop entry, posted it as
gnome-settings-daemon, and showed a new critical banner for every
`PropertiesChanged` carrying `Result=oom-kill`. Luma resolves the unit to the
app (`app[-launcher]-<id>-<n>.scope`, `app-<id>[@n].service`,
`dbus-<bus>-<id>@n.service`, `\xNN` escapes decoded); an app ID with no
desktop entry still gives its last component ("Chromium"), and anything that
is not an app is described plainly ("A background task", "A terminal tab").
The notice reads "Memory Full — Stage was stopped because memory was full.",
comes from Monitor (`io.luma.Monitor`) with the stopped app's icon, and stops
within 10 seconds update that one notice ("Stage and 1 other app were
stopped…"); a repeated signal for the same unit is ignored. The logic is in
`gsd-oom-notice.c`, tested by `gsd-oom-notice-test` in the spec's `%check`
(meson suite `luma`), modelled on the two kills of 2026-09-22 (a Chromium
scope and a `luma-dev-env-*` service). Dropping this patch restores GNOME's
anonymous notice.

`0003-luma-remove-donation-reminder.patch` removes the upstream donation
producer from the housekeeping build and its startup/shutdown hooks. The shared
package serves desktop, tablet and mobile on both CPU architectures. Existing
settings keys remain compatible, with the enable key defaulting to false; even
a retained true value cannot activate code absent from the binary. Packaged
checks reject the campaign title, body and URL in gsd-housekeeping. Other
notifications and housekeeping tasks retain their existing behavior.

`0004-luma-power-display-on-resume.patch` adds the power key
`display-on-resume` (default true: upstream behaviour). A handset resumes from
suspend to idle for Wi-Fi wake packets and timers, and gsd-power turned the
panel on after every resume, then took Mutter's idle-time reset and the
Shell's `WakeUpScreen` as user activity, so a phone in a pocket lit its lock
screen (and its keyboard) every couple of minutes. When the key is false the
screen stays off at resume and, for `DARK_RESUME_GRACE_MS` (2 s), those two
are ignored; the user-active watch is re-armed, so real input still unidles.
The choice is taken when the suspend starts, because both can arrive before
logind's `PrepareForSleep(false)`. The handheld Shell's power key wakes the
screen. Luma's handheld profile (`config/mobile/luma-shell-handheld.dconf`)
sets it false; it only matters on devices that suspend (Husky). Packaged
checks require the key in gsd-power and its schema.

`0005-luma-power-dark-resume-sleep-again.patch` makes such a dark resume
short. Mutter restarts its idle time on every resume, so each wake (a Wi-Fi
packet for an open socket, a timer) kept the handset up for the whole
`sleep-inactive-battery-timeout` (120 s on handheld): ~7 % of the night awake
at ~0.5 A on a Pixel 8 Pro. After a dark resume gsd-power now takes the
inactive-sleep action again after `DARK_RESUME_SUSPEND_TIMEOUT` (15 s), through
`idle_set_mode`, so session and logind inhibitors still hold it off; while
inhibited it checks again every 15 s. Real input ends it, and a panel switched
on without input (the handheld Shell's power key sets `PowerSaveMode`
directly) returns the idle mode to `NORMAL`, so the ordinary watches blank
(30 s) and sleep (120 s) as after any use; left at `BLANK`, the blank watch
was refused and the panel stayed on. While it runs the ordinary sleep idle watch is ignored: on Husky the
idle clock runs on through s2idle, so a watch armed at the previous resume
expired while asleep and suspended the phone 0.3 s after the next wake. The
idle mode is left at `BLANK` rather than `SLEEP` at resume. Only active with `display-on-resume=false`. Packaged
checks require `dark_resume_suspend_cb` in gsd-power.
