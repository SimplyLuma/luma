# Luma Waydroid hardware integration

These patches apply to Waydroid's `android_hardware_waydroid` `lineage-20`
branch at commit `85f31a9103b84faba24eb7cbca47750d12e64e4b`.

Project Luma keeps Waydroid visibly credited as the initial Android container
engine. This patch family owns only Luma's converged host-window integration:

- one Prairie client-side title component for Android application surfaces;
- real Wayland move, minimize, maximize, restore, and close controls;
- per-task window resize instead of a shared Android-display hotplug;
- preservation of the host window through bounded Android activity relaunches;
- shared App Kit window and content-island geometry from the platform SDK;
- task-aware Android Back navigation in the Prairie title component;
- host-owned pointer presentation on desktop and tablet, so crossing an
  Android window never swaps to Android's density-scaled cursor;
- one posture switch so handheld presentation can omit desktop controls without
  maintaining a second Android runtime.

The live development lane may install the rebuilt `hwcomposer.waydroid.so`
through Waydroid's documented vendor overlay. That overlay is disposable test
state, not a release artifact. Accepted changes are rebuilt into both pinned
x86_64 and AArch64 vendor images, whose complete resolved manifests and hashes
are recorded under `config/android/`.

Do not implement this surface as a GNOME Shell extension, window-matching CSS,
or a second wrapper window. Android content and its window controls must remain
one Wayland toplevel with one lifecycle and one input coordinate space.

## Effective build order

`0019` adds the shared Luma settings glyph beside Android Back. It sends only a
package-scoped presentation request through a bounded, system-UID-only channel;
the host opens the native Luma compatibility panel. Normal sound controls remain
in Luma. The initial panel exposes mouse-as-touch input and explicitly reopens
the app after a preference change.

`0020` collects xdg-output logical monitor geometry before initial display
calibration. In multiwindow mode the canvas covers the logical desktop union,
so a window is not clipped to the first portrait output. Touch presentations
follow runtime screen changes (`0028`); per-monitor density transitions still
require separate implementation and device qualification.

`0021` sizes a task window without host chrome (handheld) by resizing its own
task, as framed windows do. It previously resized and hotplugged the whole
Android display on every configure, which left fixed-size apps letterboxed.

`0022` gives Android text fields the host keyboard. The composer speaks
`zwp_text_input_v3` and serves a system-UID-only channel
(`luma-text-input-channel.h`) to `LumaInputMethod`, a window-less input
method: a field asking for a keyboard enables host text input, and the
host's commits, preedit and deletions are applied to the field. Android's
own keyboard window, which blacked out the app behind it and lost focus
while typing, no longer appears.
While a field has the host keyboard, a window the host shortens to keep the
keyboard clear does not resize its task: that relaunched most activities,
which dropped the field and closed the keyboard. The bridge uses
text-input v2 `show_input_panel`; on v1 a repeated enable requests the panel.
The host keyboard's height over the focused task reaches the input method as
an inset; its empty, transparent input view takes that height, so apps resize
or pan above the keyboard as on a phone, while the window stays anchored at its
top. With no host keyboard on screen (a computer with a real keyboard) the
view is 0 high: the framework adds input views with `WRAP_CONTENT`, for which a
plain `View` took the whole display and left apps no room while a field had
focus. `tests/android/keyboard-space.py` checks both cases on an emulator. The app's
`versionCode` rises with each image that changes it, so Android drops an update
installed over an older image's copy. That Android window is not mapped while the input method is connected.
Handheld task windows map maximized at the full work area: mapped at Android's
default freeform size, the shell centred them and kept them off to the side
once the task grew (an app's first launch, a browser tab it opens).

`0023` presents video layers without risking the composer. A YUV or other
multi-plane buffer from minigbm is first offered as a dmabuf (minigbm's private YV12
code sent as `YVU420`, every plane) with `zwp_linux_buffer_params_v1.create`,
the compositor's answer awaited on a private queue: accepted, it is shown
zero-copy; refused, that format and modifier are converted for the rest of
the session: mapped, converted to RGB with libyuv and sent over wl_shm.
`create_immed` turned any refusal into a protocol error that disconnected
and aborted the composer, leaving Android without a display until it
restarted. Conversion runs before the window lock that input handlers share,
once per frame; converted buffers survive geometry changes, since they
re-read their handle every frame, and a buffer presented again in
consecutive frames (paused video under moving UI) is neither converted nor
damaged. Other dmabuf layers are forwarded only in a format and modifier the
compositor advertised. libwayland-client treats a full send buffer as fatal,
so while the compositor is not reading (the screen waking, a modeset) the
composer drops frames instead of queueing them. Every five seconds with video on screen
the composer logs `frame stats:` (compositions, new buffers, skipped, dmabuf
or shm), since Android's timestats does not track video layers.

`0024` derives Android's density from the output in touch presentations
(Luma reserves its bars: `persist.luma.status_bar_px` or `nav_bar_px` > 0):
the output's physical pixel density, snapped to an Android bucket, published
as `ro.sf.lcd_density` when the composer starts instead of when the first
window calibrates (420 on a Pixel 9). The desktop, and outputs reporting no
physical size, keep 180 per scale step. The value is also published as
`luma.touch_density`, for the host to switch presentations at runtime through
WindowManager's forced density, since `ro.sf.lcd_density` is set only once.

`0025` makes every call into Android's task manager (focus, removal, the title
bar's Back) from one worker thread that holds no lock. Android removes a task
with the window manager's lock held and waits for the composer's window lock in
`closeRemovedTask`; a host listener that called `setFocusedTask` at that moment
waited for the window manager's lock. Listeners also run inside `hwc_set()`,
which holds the window lock while it creates a window and waits for the
compositor, so dropping the lock in the listener is not enough. Both sides then
stood still until Android's watchdog restarted the system about a minute later.
Back's key events follow the focus through the same queue.
`tests/android/task-call-queue.cpp` runs the queue against both locks, with the
direct call as its failing control.

`0026` paces Android's pictures to what the compositor draws. A compositor
copies every shm buffer when it is committed, seen or not, and before it draws;
sent faster than it copies, pictures kept it from drawing, and the staging
memory of those copies is given back only when it draws. The composer asks for
a frame callback and, once the oldest question has gone unanswered for 25 ms,
holds plain picture updates back, their fences completed. New windows and
changed geometry always pass. When the compositor has drawn, Android draws the
held picture anew. A lost answer cannot keep the last picture back: it is sent
after 1 s, doubling to 32 s, and asks again. Callbacks of a destroyed surface
are never answered; each leaves its small client object until the host
connection ends.

`0027` sends RGBA pictures in Android's own order when the compositor offers
`ABGR8888` over wl_shm, as a plain copy. They were swapped to BGRA on the CPU,
and swapped back by the compositor's GL driver, which for that needs a second
texture with every picture. Opaque (RGBX) pictures, converted video and the GL
readback path keep their order.

`0028` keeps Android's display at the size of the built-in screen in touch
presentations. A window without a task (the splash, the boot picture) is
configured to the work area below the host's bar; the display took that size
and every app was short by the bar's height. The display also took its size
only once, when the first window calibrated, and SurfaceFlinger clips every
task at it: on a foldable an app opened folded kept only its left part after
unfolding. The composer batches the host's output events with one
`wl_display_sync`, takes the new logical bounds and announces the display
again. A desktop keeps its canvas (`0020`).

1. `0001-prairie-native-android-window-chrome.patch`
2. `0002-prairie-host-pointer-policy.patch`
3. `0003-luma-appkit-content-island.patch`
4. `0004-luma-surface-treatment-frame.patch`
5. `0007-lumaui-current-inset-frame.patch`
6. `0008-luma-desktop-window-behavior-recovery.patch`

Historical `0005` requires intermediate sources absent from both the pinned
upstream tree and the preserved Sep12 files. Preserve `0005`, `0006` and that
backup as evidence; do not append them blindly to a clean build. `0008`
reconciles their desktop InputMethod suppression, close handling and transparent
calibration against the actual pinned source. It carries forward the Sep12
logical-to-pixel correction and uses a tested in-process resize worker. It
now retries a missed final size twice at 1.5-second intervals. Actual Android
task-layer bounds acknowledge completion; clipped host buffers do not. Close
and newer configure generations cancel stale retries without a window pointer.

Both clean and incremental builders apply the effective six-patch sequence and
compare the three shared frame headers, resize-worker header and Figtree notice. The
incremental state includes both new patch hashes, so an older prepared tree
cannot silently retain its older behavior.

`0007` takes geometry and colors from current `lumaui.window` and `lumaui.colors`
tokens, with the same native symbolic control SVGs: 46px title row, 30px controls,
8px left/right/bottom content gutters, 20px outer and 12px island radii. Android
Back sits immediately before Minimize. The platform SDK installs the generated
glyph header alongside the compatibility frame header.

`0008` leaves move/resize ownership with `xdg_toplevel_move/resize` and the real
pointer/touch seat serial. A sleeping worker coalesces pending requests per task;
it delivers the final resize immediately or a held-still drag after 1.5 seconds.
Android socket waits never run on the Wayland input thread. Host chrome painting
during resize is limited to 30Hz, with the final geometry always painted.
Untransformed task layers retain their natural scale and clip at the content
boundary. The composed-canvas path still uses its existing crop/input transform.

Source checks are not image qualification. Run
`python3 tests/android/windowing-patch-series.py PINNED_HARDWARE_CODELOAD_ARCHIVE`
and `bash tests/smoke/android-windowing-source.sh` for applicability and compiled
primitive/worker checks. Complete HWC/image compilation, actual mouse/touch
move/resize/maximize/restore, missing-size recovery, accessibility, visual
shadow parity, media-layer regression and upgrade/rollback remain required.

The patch includes the pinned Figtree 2.0.3 variable font used by native Luma
title bars. Its expected SHA-256 is
`26ad3db9b31ff7dde67a91ff515d022d2f495cd506590699cf264f0bfe6fb714`.
The unmodified copyright/OFL notice is pinned to Google Fonts commit
`a60a77e14f28abd4ef243a1b5dfc48df0cec5205`, SHA-256
`140d37233e7f3ce7313798befa9600893bcceaf41a55fa0fa5ad52f7f657a268`.
It is included in the source and installed at
`/vendor/etc/licenses/prairie-figtree/OFL.txt` alongside the font module.
It also vendors the official wayland-protocols 1.31
`fractional-scale-v1.xml` definition required by this pinned upstream hardware
revision; its SHA-256 is
`5941de5d28f427ecdadddc8623a6f6af0a30b0ab4726847236ba7a7652b81316`.
The patch deliberately leaves `vendor.waydroid.task@1.0` unchanged. Prairie's
per-task resize request uses a versioned local `SOCK_SEQPACKET` channel between
the hardware composer and task service. The service validates the Android
system UID with `SO_PEERCRED`, exact message size/version, and task bounds
before calling Android's task manager. This avoids silently changing a frozen
HIDL transport ABI.

The desktop component is intentionally absent when Android property
`persist.luma.device_class=handheld`. Desktop, tablet, and handheld therefore
use the same compositor and Android runtime; posture changes only presentation.

The second patch consumes SurfaceFlinger's cursor layer without assigning it a
Wayland cursor role on desktop and tablet. Mutter remains the one cursor owner,
including theme, size, scaling, and accessibility settings. Handheld retains
Waydroid's upstream cursor path for the cases where Android itself owns the
complete presentation surface.

The third patch consumes the platform's toolkit-independent frame primitive and
its generated design tokens. Both preparation paths compare the vendored header
bytes against `src/luma-platform/compat` and reject drift. The frame remains a
subsurface of the app's existing toplevel. In SurfaceFlinger-composed RGB mode,
Wayland viewporter fits the existing canvas to the island; pointer, touch and
stylus coordinates use the inverse scale. Resizing this mode does not change
Android's display or its working video composition policy. Other task windows
retain the existing task-resize bridge. No additional resident process is added.

This third patch is a source candidate: full HWC compilation, coherent ARM
system/vendor image construction, runtime graphics/input/accessibility and
cold-boot/rollback checks remain open. Do not admit it from source checks alone.
See `docs/changes/2026-09-06-android-appkit-frame.md`.

`0009-luma-frame-buffer-thread-ownership.patch` fixes an installed clean-boot
Scudo double-free in `redraw_titlebar`: the HWC creation thread and Wayland
configure dispatcher could replace the same proxy/mapping simultaneously.
Frame storage and geometry share a per-window recursive lock. Opaque never
reused listener generations resolve to strong window owners through a bounded
weak registry; retirement precedes collection removal, and cached pointer/touch
input retains generations rather than dereferencing destroyed surface proxies.
Native concurrency checks run the actual redraw body with mapped memory and
require the unlocked control to fail. Compiled callback tests exercise retired
handles, in-flight lifetime, concurrency, stale generations and capacity refusal.
Installed repeated close/reopen and resize controls remain mandatory.

`0010-luma-authoritative-task-removal.patch` adds the backward-compatible window
HAL 1.3 task-removal method. Android TaskStackListener supplies the authoritative
task ID; only system_server UID 1000 can retire its host surface. Healthy
minimized windows remain alive. Resize work is cancelled before collection
locking, callback admission is retired before erase, and existing in-flight
listeners keep their strong owners. Native task-removal tests cover unauthorized
UIDs, unknown/zero IDs, minimized survivors and callback lifetime.

`0011-luma-mandatory-initial-task-resize.patch` prevents an old composed layer
from acknowledging and cancelling a newly queued resize before its first socket
delivery. The worker owns the first dispatch under the existing generation lock;
retry, cancellation and value-only thread ownership remain unchanged. A blocked
worker regression fails with the preceding header and passes with the corrected
header. Composed layer bounds remain weaker than package-manager task bounds;
installed close/reopen content-size stress is required before acceptance.

`0012-luma-shared-composer-rpc-threadpool.patch` matches the module's HIDL
thread pool configuration to the maintained composer service's four-thread,
caller-joins pool. Configuring one thread after service registration has started
the shared pool causes libhwbinder to abort; configuring earlier can silently
reduce the service's capacity. Both initializers now request the same existing
four-thread ceiling. Genuine Binder failures and Wayland disconnect reporting
remain intact. Actual repeated session restart and cold-boot qualification are
required; the preceding image's startup tombstone remains a failed control.


`0014` releases the per-window chrome lock before HWC adapter invalidation in
xdg task, xdg display and legacy configure callbacks. A VM mouse-resize test
reproduced an adapter/window lock inversion: configure waited for the adapter
while present waited for the window. The strong callback owner retains the
window while the lock is released. The patch-series check compiles these exact
callback bodies against a two-thread adapter/window harness. A control which
removes the unlock reproduces the cycle and exits with a bounded failure.
Full Android compilation and a repeat of the real resize workload remain
necessary; the host harness alone does not qualify graphics or smoothness.
