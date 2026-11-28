# Capsule portal identity (design note)

Status: proposed. Needs an xdg-desktop-portal patch change; nothing is
implemented in the installer yet.

## Problem

A Podman capsule reaches xdg-desktop-portal through its own xdg-dbus-proxy
(`launcher._start_bus_proxy`). The portal names a caller from the process
that owns the connection, which is the proxy. The proxy runs in the
launcher's cgroup (the desktop's `app-gnome-*.scope`), not in the SELinux
application domain or an `app-luma-NAME-PID.scope`, so portal patch 0005
(`xdp-app-info-luma.c`, `is_luma_application`) does not recognise it and the
portal treats every capsule as the host. Every permission row a capsule
creates is stored under the empty app ID, shared by all capsules and by host
programs: a `devices camera "" yes` row lets every capsule use the camera
once any one of them, or a host program, was allowed.

## Why the installer cannot fix this alone

The installer side is small: `closure_launcher.enter_scope(app_id)` before
the proxy starts puts the proxy in `app-luma-NAME-PID.scope`, and
`app_identity.resolve` already names an installed application from that
scope. The portal would then store camera, screenshot and location answers
per application.

It would also change how the portal hands files to capsules. Patch 0005
makes every named Luma application sandboxed: the file chooser and other
portals return document portal paths (`/run/user/UID/doc/ID/NAME`,
`session_boundary.document_portal`). A capsule cannot see them: the document
portal's FUSE mount refuses Podman's user namespace, and crun fails the whole
start when it is bound in (`launcher._launch_deb`). Capsules rely on the
portal treating them as the host, so real paths come back and their shared
folder view (`sandbox_permissions`) covers them. Naming capsules with the
current patch breaks every file a capsule opens or saves through a portal.

Returning a different kind from `Identify` does not help either: 0005
refuses any kind other than `luma` and `host`, so every portal call from a
capsule would fail.

## Proposed change

1. Portal (patch 0005): `Identify` may answer the kind `luma-host-files`.
   The portal creates the Luma app info with the application's ID, so
   permission rows are per application, but keeps host file semantics for it:
   no document export, real paths in file chooser, OpenURI and the other
   portals that export documents. This must be written against the
   xdg-desktop-portal 1.22 source, checking each place that branches on
   `xdp_app_info_is_host` or exports documents, with a test per portal.
2. Installer: `app_identity.identify` answers `luma-host-files` for a
   process in the scope of an installed Podman capsule (record format `deb`,
   `rpm` or `portable` with an image). `launcher._launch_deb` enters the
   application's scope before `_start_bus_proxy`, as the store launcher does.
3. Order: the portal change ships first. The installer change is gated on it
   (an installer that names capsules before the portal understands the kind
   refuses every portal call from them).

## Answers already stored under ""

The empty ID is also the host's key, so its rows stay as they are. A newly
named capsule starts with no row of its own; nothing is copied from "".
The camera portal (camera.c) asks when an application has no answer and
stores the reply, so an application that relied on the shared "yes" is asked
once, never silently refused, and a shared "no" no longer refuses capsules
that were never asked. Screenshot asks the same way; ScreenCast always shows
its chooser.

## Related

- Chromium and Electron capsules reach the camera only through the portal
  (`WebRtcPipeWireCamera` in `capsule_runtime.CHROMIUM_FEATURES`); until this
  change lands their answer is the shared "" row.
- The native `pipewire-0-application` socket carries no ID either; per-app
  native sockets are a separate change.
