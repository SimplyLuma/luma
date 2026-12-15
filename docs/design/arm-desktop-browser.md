# Shared desktop browser engines

The native Viola host, packaging and UI source are shared between desktop CPUs.
The engine is an architecture-specific retained input, with no Chromium rebuild
needed to change the host UI.

| CPU | Retained engine | Archive SHA-256 |
| --- | --- | --- |
| x86_64 | native60 | `2cb8ddd417e3e1b1e59ba7581472ebb3be7d2719509c8d0799ab2c8eea5abe53` |
| aarch64 | native61 | `efb4fba7397af572161989e4a901ce58233c02ce3455e4e69ee14823c0ec8ab7` |

The ARM desktop preview requires native32 or later. Its source-built engine
includes the native shared-memory frame transport used by the installed
`desktop-arm-preview` profile (engine patch 0002). native33 is native32 with
engine patches 0003 (one tab in a new private window) and 0004 (a site's
HTTP sign-in drawn by the host). native36 is native33 with engine patch 0005
(WebRTC readback fallback outside the context lock). native38 is native36 with
engine patch 0006 (extension prompts drawn by the host), native40 is native38
with engine patch 0007 (audio streams named Viola), native42 is native40
with engine patch 0008 (extension removal, menus and popups for the host), and
native44 is native42 with engine patch 0009 (render-state churn between windows);
only `chrome` differs. native50 is native44 with engine patch 0010 (the overlay's
find channels in the bridge's contract); only `resources.pak` differs. native53 is
native50 with engine patch 0011 (the active match's rect in find:result). native57
is native53 with engine patch 0012 (the wake lock through the portal's Inhibit
inside a Flatpak); only `chrome` differs. native59 is native57 with engine patch
0013 (the Luma Connect tab sync bridge); `chrome` and `resources.pak` differ.
native61 is native59 with engine patch 0014 (input in frames from other sites at
every display scale); only `chrome` differs.
The ARM64 executable has SHA-256
`147e44b2f2cd38bf27ddd805e48b7c3e37f65f1f99c14af88e1f2987f760e232`. On x86,
native37 is native35 with engine patch 0006, native39 is native37 with 0007,
native41 is native39 with 0008, native43 is native41 with 0009, and native49 is
native43 with 0010 (`resources.pak` only), native52 is native49 with 0011, native56 is native52
with 0012, native58 is native56 with 0013, and native60 is native58 with 0014.
The earlier mobile native31 input remains historical provenance; it cannot
substitute for the desktop preview's current engine. Upstream notices and license
files remain inside the admitted archive.

An admitted input is not runtime qualification. The ordinary RPM check suite and
real installed-browser checks must pass before release. The architecture chooses the
engine input; it does not select a second application source tree or UI fork.

Both retained engine inputs are available in content-addressed
`media.simplyluma.com/inputs/viola-engine/<archive-sha256>/<filename>` paths,
with original license notices beside them. Native browser CI selects both CPUs
for shared host or packaging changes. An architecture-specific engine manifest
change selects only its CPU; workflow-only edits preserve already checked
packages. An explicit workflow dispatch requests fresh builds on both CPUs.

## Native runtime checks

`desktop-browser-runtime.yml` runs the installed ARM package on a native ARM
worker without rebuilding Chromium. Its fresh GNOME fixture initializes an
unlocked encrypted keyring, as a normal PAM login would, before starting the
browser. Otherwise Chromium can wait for an invisible Secret Service prompt.

The fixture captures the actual compositor through PipeWire and admits real
pointer and keyboard events through the compositor. Acceptance requires matching
window, target and tab identities, trusted DOM events, fresh presented frames,
pixel samples, resizing, minimizing/restoring, and a successful host/engine close
with no outstanding frame leases. A successful RPM run establishes that package's
mechanism; it does not qualify a different Flatpak deployment or an OS image.
Signed Flatpak installation and exact-image install/update checks remain separate
release requirements.
