# Shared Chromium engine inputs

The engine uses one pinned Chromium checkout and one shared product patch stack.
Architecture differences belong in the small GN profiles. Desktop and mobile
hosts use the same engine inputs; their window and device integration lives in
host components and device profiles.

`upstream.env` pins Chromium 151.0.7922.72 and its exact commit. Apply
`patches/0001-shared-product.patch` to that unmodified checkout with `git apply`.
The patch includes the complete 169-file product delta, including binary assets
and executable modes. It was independently applied against the exact upstream
preimages and checked byte for byte. It records source inputs, rather than an
assertion about an earlier ARM build's undocumented compiler arguments.

Combine `profiles/common.gn` with the architecture profile. The ARM profile
bounds link memory by disabling ThinLTO; upstream Linux ARM64 CFI is already off.
The x64 profile retains upstream's official CFI/ThinLTO defaults. Both retain the
upstream PGO default. These are explicit producer profiles, and a generated
build graph does not establish runtime qualification.

`0003-native-incognito-single-tab.patch` applies after `0001`: with the native
frame (Linux), a new private window keeps the single new tab Chromium opened and
the host focuses its address entry, instead of a second about:blank tab.

`0002-native-shared-memory-diagnostic.patch` adds the raw shared-memory
capture selected by `--viola-native-shm-frame-probe`. Its default DMA path
remains unchanged. The installed ARM desktop profile
(`desktop-arm-preview-frame-profile.json`, `frame_transport: shm`) selects it,
so every ARM desktop engine (native32 onward) applies it; without it the ARM
desktop shows no page.

`0004-native-http-auth.patch` applies after `0003`: on Linux, when a Viola
window owns the tab, Chromium's HTTP authentication request (the site's own
user name and password, not a page form) goes to the host on the permission
notice channel as `{type: 'login'}` instead of a tab-modal dialog on the
undisplayed browser window. The host answers `permission:respond` with
`decision: 'signin'` and the credentials, or `dismiss`. Requests queue one at
a time in the product shell.

`0005-webrtc-readback-fallback-outside-context-lock.patch` applies to any
point of the stack (it touches only Blink's WebRTC frame adapter). When the
asynchronous YUV readback of a GPU video frame fails, the raster interface
reports it from the command buffer's query callback while it holds the media
context lock; the adapter's fallback took that lock again and deadlocked the
renderer's media thread. The fallback now runs as its own task. Viola's
media preview reads back every frame of a background tab's video
(`captureStream()` into WebRTC), and on ANGLE GL that readback fails for
hardware-decoded and other GPU video frames, so without this patch a playing
video freezes its tab once the tab is in the background.
`0006-native-extension-prompts.patch` applies after `0005`: on Linux, when a
Viola window draws the tab (or, for an extension's own page or a re-enable,
the profile's most recent Viola window), Chromium's extension install,
re-enable and permission prompts go to the host on the permission notice
channel as `{type: 'extension'}` (title, permission heading and lines, accept
and cancel labels) instead of a browser-modal dialog on the undisplayed
window. The host answers `permission:respond` with `allow` to accept, or
`dismiss`. The installed notice goes the same way as
`{type: 'extension-installed'}`, and an update that adds permissions (which
disables the extension) asks to accept them and re-enable it. Prompts queue
one at a time after sign-ins.

`0007-pulse-stream-app-name.patch` applies after `0006` (it touches only
`media/audio/pulse/pulse_util.cc`). The audio service runs in its own process,
which never receives the browser's application name, so its PulseAudio
contexts fell back to "Chromium". Unbranded builds now fall back to "Viola",
and playback and recording streams carry `application.id` and
`application.icon_name` `com.rhyme.viola`. Mixers show Viola, and the
session's saved per-application stream volume is Viola's own instead of one
shared with every other Chromium build.

`0008-native-extension-lifecycle.patch` applies after `0007`. Removing an
extension (its Remove button, the Web Store's Remove, an extension's own
`management.uninstall`, a menu's Remove) asks on the same channel as `0006`
(`{type: 'extension', danger: true}`) instead of in a dialog on the
undisplayed window, where it waited unanswered. The Web Store's package
download is not listed in Viola's downloads or notices, as Chromium's own UI
never lists it. The sidebar state's extension rows carry `pinned` and list
pinned extensions first, and follow installs, removals and pins. An
extension's context menu (pin, site access, options, remove) is described on
the native menu channel so the host draws it. The host's own DevTools session
on a popup no longer turns the popup into an inspected one, which opened a
DevTools window beside it and kept it from closing. On the Web Store, the
banner asking to switch to Chrome to install is hidden, as Viola installs from
it; the browser still identifies as Chromium.

`0009-render-state-churn.patch` applies after `0008`. With two windows
open, each window's reconcile wrote its own active tab (and a fresh
`lastAccessed`) into the shared organization's workspace, which notified every
window, whose reconcile wrote its tab back: the windows overwrote each other
at frame rate for as long as both were open, and each pass pushed a full
render state to every sidebar page, which re-rendered and republished it to
the host. A window now writes its active tab and workspace only when they
change for that window (and once more after a synced organization replaces
them). Separately, the handler serializes each render state and sends it only
when it differs from the last one sent; a reload of the page, a
`download:update`, or the shell's `sidebar:collapsed` and `permission:prompt`
edits of the page's copy make the next state go out.
`--vmodule=viola_message_handler=1` logs tab changes and sent or unchanged
states.

`0010-native-find-contract.patch` applies after `0009`. The overlay surface's
find channels (`find:query` and `find:close` sent, `find:result` received)
were in the generated contract's policy but not in its implemented set, so the
bridge threw on `vela.send('find:query')` and `__violaHostReceive` threw on
every `find:result` before any listener ran. The native host's find on page
uses them, so they are now implemented. `ViolaUIBrowserTest.
OverlayBridgeCarriesNativeFind` covers the send, a delivered result and the
channel policy.

`0011-native-find-rect.patch` applies after `0010`. `find:result` also
carries `final` and, while there is an active match, its `rect` in the page
view (DIPs), so the native host can keep the match clear of what covers the
page (its bar, a TV keyboard). `ViolaUIBrowserTest.
NativeFindResultCarriesActiveRect` covers the payload.

`0012-portal-wake-lock.patch` applies after `0011` (it touches only the Linux
power save blocker). Inside a Flatpak sandbox (`/.flatpak-info` or
`FLATPAK_ID`), a wake lock calls `org.freedesktop.portal.Inhibit.Inhibit`
(idle for display locks, suspend for app-suspension locks) and keeps the
returned request handle; releasing the lock calls `Request.Close` on it. The
app needs no `org.gnome.SessionManager` access. Outside a sandbox, or if the
portal call fails, the GNOME and Freedesktop paths run as before.

`0013-luma-organization-sync.patch` applies after `0012` (it
touches only the Viola WebUI bridge and organization store). The native host
syncs the open tabs with the person's other devices (Luma Connect) through two
sidebar invoke channels: `sync:export` answers
`ViolaOrganizationStore::ExportOrganizationForSync()` with the store's
revision, and `sync:apply` takes a merged organization with the revision it was
merged against and calls `ApplyOrganizationFromSync()` (which closes the pages
of tabs named in a workspace's `syncRemovedTabIds`, navigates moved URLs and
keeps the window's active tab, lens and device-local settings). A revision
that moved since the export answers `stale` and changes nothing, so a tab
closed a moment earlier is never brought back by an older merge. The render
state carries `organizationRevision`, which moves with every organization
change, so the host exports only after a change. A private window's profile
has no organization store and answers neither channel.
`ViolaUIBrowserTest.SidebarBridgeExportsAndAppliesOrganization` covers both.

`0014-emulated-frame-input.patch` applies after `0013`. The native host sizes
a page with device emulation, whose `scale` is the display scale, and sends
input through the `Input` domain. Both went wrong in a frame from another site.
`WebFrameWidgetImpl::GetFrameSinkIdAtPoint` hit tested without undoing the
emulation scale, so at any scale but 1 the browser's geometry check refused the
frame and the outer page got the event; it now undoes it as input events do.
`Input.dispatchTouchEvent` converted points to the frame's coordinates although
the touch emulator and the event router expect the root view's, so a tap
missed by the frame's offset at every scale; they stay in the root view's
coordinates. `LocalFrameView::InputEventsScaleFactor` applies the emulation
scale to the main frame's widget only, so a frame of the page's site inside
another site's frame is right too. The browser's geometry check is unchanged.
`WebFrameWidgetImpl::ViewportToRootFrame` undoes the scale as well, so a drop
(`Input.dispatchDragEvent`) lands at its point, and
`RenderFrameHostImpl::ShowPopupMenu` gives the native host a child frame's list
position without it, as a main frame's already is.
`tests/os/gate/viola-frame-input.py` covers mouse, touch, pen, wheel, drag, drop
and keys in nested frames at several scales; the release gate runs it.

`0015-links-to-apps-ask-in-the-host.patch` applies after `0014`. Chromium asks
"Open xdg-open?" in a tab-modal dialog. On the engine's hidden display nobody
sees it, and it blocks its page for good. `ViolaLinkPrompt`
(`ui/views/viola/viola_link_prompt.cc`) takes its place whenever a Viola window
exists: the link goes to the host as `{type: 'link'}` on the permission channel
with the origin Chromium attributes it to (the redirecting server, or the frame
that asked together with the page around it), and the host asks, opens the
address through the desktop and answers `allow`, `always` or `dismiss`. The page
is not blocked meanwhile. Links that need no question (`mailto:`, a site the
person allowed before) take the same way with `ask` false. A question shows only
over its own tab, goes when the tab leaves its site, and one tab has one at a
time. Chromium's rules stay: the denied schemes, who may be remembered, and one
request per user gesture. The host's commands go to a page from outside it, so
the ones that are the person's own step (address, reload, back, a tab, a link from
another app) call `PermitLaunchUrl()` where they arrive, in
`ViolaMessageHandler::HandleSend` and `StartupBrowserCreatorImpl`. It is never
inferred from a navigation: Chromium's automatic reload of a network error page is
browser-initiated too, and a server could make a page ask in a loop with it.

Do not replace a released engine merely because these inputs build successfully;
its native rendering, input, resize and window lifecycle checks must also pass.

Chromium's license is preserved in `CHROMIUM-LICENSE`. The custom Viola source
headers separately specify GPL-3.0; that notice remains in the patch, with the
GNU version 3 license text preserved in `COPYING-GPL-3.0`. These notices cover
their respective code, rather than assigning Chromium's license to the custom
product delta. Retain the checkout's AUTHORS, LICENSE and all third-party
notices when building or distributing it.
No binary engine or generated build output belongs in this directory.

## Preparing a producer

Start with a Chromium checkout at the exact `CHROMIUM_COMMIT`, with its DEPS
revisions synchronized by `gclient sync`. Run that checkout's maintained hooks
for Clang, Rust, Node and sysroots; keep their exact DEPS package versions. ARM
cross-compilation uses the Linux x64 host tools and the checkout's pinned Linux
ARM64 sysroot. The host compiler version alone does not prove the complete
cross-compilation inputs are installed.

Source-version generation supports the following explicit upstream controls;
use them when building from a verified source export without Chromium's Git
metadata. Do not substitute a surrounding Luma repository's Git identity.

```sh
. /path/to/chromium-engine/upstream.env
export BASE_COMMIT_HASH="$CHROMIUM_COMMIT"
export BASE_COMMIT_SUBMISSION_MS="$CHROMIUM_BASE_COMMIT_SUBMISSION_MS"
export DEPOT_TOOLS_UPDATE=0
```

Keep the concatenated common and architecture GN arguments, evaluated GN
arguments, compiler and sysroot inventory, actual build commands, source and
patch hashes with the producer's private build receipt. Preserve the completed
Ninja outputs for subsequent incremental builds. A shipping runtime also needs
its resource packs, locales, required shared libraries, crash handler and sandbox
configuration; a standalone `chrome` ELF is not a complete runtime.

When a private source export preserves a different owner for nested Git
repositories, keep Git's ownership protection. Validate each actual repository
root and HEAD against the pinned DEPS before granting a process-only
`safe.directory` entry for a metadata generator. The exercised ARM producer
requires literal entries for `third_party/angle`, `third_party/dawn` and
`third_party/swiftshader`. It records those exact environment values and proves
the repository metadata, generators and root Git configuration stay unchanged.
Do not use a wildcard or modify global Git trust for this purpose. An ordinary
checkout owned by its builder does not need this exception.

The exercised bounded service also gives build children a private home and
cache directories inside its admitted build-state tree. Dawn's pinned Go
source generator needs explicit `GOCACHE` and `GOPATH` in that environment.
It uses `GOENV=off`, `GOTOOLCHAIN=local` and `GOFLAGS=-mod=readonly -p=2`, with
the actual Go binary, `go.mod`, `go.sum` and generator hashes retained before
and after the build. This exact source revision has no Dawn vendor directory
or Go workspace; do not override a future revision's vendoring policy by
copying these flags without checking its inputs. The source generator has
actually completed with these controls. Host account homes and global tool
configuration remain outside the build environment.

The exercised Python interpreter also receives `PYTHON_CPU_COUNT=2`. Blink
bindings generation creates its own multiprocessing pool from
`multiprocessing.cpu_count()`, independently of Ninja's job count. The producer
verifies that both `os.cpu_count()` and `multiprocessing.cpu_count()` return two
and records the actual interpreter and generator hashes. An interpreter that
does not honor this control requires a separately verified bounded setup; do not
assume that lowering Ninja concurrency also limits these child pools.

The ARM experiment has compiled the changed capture translation unit and linked
the full Chrome target with the unaltered strict compiler flags. Its complete GN
runtime inventory has been assembled with resource packs, locales, notices and
an independently built sandbox helper. The producer retains its raw binary,
debug data and completed objects. These build results do not establish native
rendering, input, resize or window lifecycle qualification.

## Recorded build sequence

Use the maintained `gclient` checkout workflow outside a containing Luma Git
checkout. Pin `src` to `CHROMIUM_COMMIT` and synchronize DEPS before patching.
The source control and Linux x64 compiler archive identities are recorded in
`toolchain-inputs.json`; the upstream hooks remain authoritative for the other
DEPS tools. Verify these hashes before invoking a recovered hook. Do not replace
missing cross-target tools with a system compiler or a mutable latest download.

```sh
# In an already synchronized exact Chromium checkout:
git apply --check /path/to/chromium-engine/patches/0001-shared-product.patch
git apply /path/to/chromium-engine/patches/0001-shared-product.patch
# The ARM desktop profile's shared-memory frames:
git apply --check /path/to/chromium-engine/patches/0002-native-shared-memory-diagnostic.patch
git apply /path/to/chromium-engine/patches/0002-native-shared-memory-diagnostic.patch
git apply --check /path/to/chromium-engine/patches/0003-native-incognito-single-tab.patch
git apply /path/to/chromium-engine/patches/0003-native-incognito-single-tab.patch
git apply --check /path/to/chromium-engine/patches/0004-native-http-auth.patch
git apply /path/to/chromium-engine/patches/0004-native-http-auth.patch
git apply --check /path/to/chromium-engine/patches/0005-webrtc-readback-fallback-outside-context-lock.patch
git apply /path/to/chromium-engine/patches/0005-webrtc-readback-fallback-outside-context-lock.patch
git apply --check /path/to/chromium-engine/patches/0006-native-extension-prompts.patch
git apply /path/to/chromium-engine/patches/0006-native-extension-prompts.patch
git apply --check /path/to/chromium-engine/patches/0007-pulse-stream-app-name.patch
git apply /path/to/chromium-engine/patches/0007-pulse-stream-app-name.patch
git apply --check /path/to/chromium-engine/patches/0008-native-extension-lifecycle.patch
git apply /path/to/chromium-engine/patches/0008-native-extension-lifecycle.patch
# ... and 0009 to 0015 in order, the same way.
# Set the version environment above; choose an admitted output tree and job count.
cat /path/to/chromium-engine/profiles/common.gn /path/to/chromium-engine/profiles/arm64.gn > "$ENGINE_OUT/args.gn"
gn gen "$ENGINE_OUT" --root-target=//chrome:chrome --root-pattern=//chrome:chrome
ninja -C "$ENGINE_OUT" -j "$ENGINE_JOBS" chrome
```

The exercised ARM producer uses the above Chrome root selection to avoid loading
omitted Blink web-test fixtures. Sandbox helper generation is a separate graph
with the same architecture/toolchain arguments and
`--root-target=//sandbox/linux:chrome_sandbox` and
`--root-pattern=//sandbox/linux:chrome_sandbox`; build its `chrome_sandbox` target.
Retain raw GN warnings and evaluated flags. Record exact output/runtime manifests,
not just the source recipe. Source exports may omit only explicitly inventoried
non-build fixture paths; a pruned export is not a full upstream checkout.
