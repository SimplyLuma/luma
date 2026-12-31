# Viola Linux changes

## 2026-12-31

- A page that opens a link to an app (a meeting, a sign-in that goes back to its
  app) asks in the action bar: which site, which app. The answer opens the link
  through the desktop, which knows every installed app. Only the person's own
  steps allow a page to ask again. Engine patch 0015, engines native65 (x86) and
  native66 (ARM).
- A start has no deadline: it waits as long as the engine lives, and after 2.5 s
  the window opens and says that the browser is starting. An engine that ends
  says so. A person's start no longer reads the whole engine for its checksum.
- A link from another app is no longer lost when the computer needs more than
  12 s to hand it to the running browser.
- A page no longer stays empty when the computer was too slow to give it the
  window's size within 3 s: that request now waits for its answer.
- Closed and opened again within about 15 s, the browser did not open: the start
  went to the process that was ending. It now gives its name back first, and an
  engine waits for the last one of its profile. A failed start that is opened
  again is a new try.
- While the saved passwords are locked, the page area says that pages wait for
  them and offers a private window. Host release native64.

## 2026-12-29

- A command that fails in a running browser is one feature that did nothing: it
  goes to the journal, the person is told when it was their own, and the windows
  stay. A new window keeps the first frame that was captured before its tab had
  an id.
- On an x86 computer without a graphics driver that can hold frames, such as a
  virtual machine without 3D, the host asks for shared memory, as on ARM.
- A window over a still page, or minimised, no longer runs GTK's frame clock.
  Host release native63; engines unchanged.

## 2026-12-28

- Synced tabs stay with the Luma account they were synced with. While another
  account is signed in, tab sync is paused, the browser says so once, and the
  person can start again with the new account. Host release native62; engines
  unchanged.

## 2026-12-14

- A frame from another site (a sign-in check, a payment field, a player, a
  map) gets mouse, touch, pen, wheel and drag input at every display scale.
  Before, a tap in such a frame never clicked, and at any scale but 100 % the
  outer page got the mouse too. A dropped file lands at the pointer and a
  list in such a frame opens at its field at those scales. Engine patch 0014,
  engines native60 (x86) and native61 (ARM); the host is unchanged. The release gate runs
  `tests/os/gate/viola-frame-input.py`.

## 2026-12-13

- A page's own fullscreen (the Fullscreen API: a video, a game) fills the
  window and the chrome steps aside; Esc or leaving fullscreen brings it back.
- The page has an input method, and with it the on-screen keyboard, only while
  it edits text, also in a frame from another site. Host release native58;
  engines unchanged.

## 2026-12-11

- On Snapdragon X laptops (Adreno, msm) pages reach the window as DMA-BUF
  frames, as on x86, instead of shared memory: each damaged frame no longer
  costs a GPU readback, a full-frame copy and a full texture upload. The
  ARM desktop profile's shared memory now applies only without a render node
  on a checked GPU driver or a GDK ARGB DMA-BUF import format (Pi 5, virtio
  VMs and software rendering keep it). Host release native57; engines
  unchanged.

## 2026-11-28

- Open tabs sync live between the person's devices signed in to Luma
  Connect: opening, closing, navigating, reordering and pinning a tab, and
  workspaces, show up on the others within about half a second. Window
  layout, the active tab, split views and settings stay on each device;
  private windows never sync. The host folds the engine's organization
  (engine patch 0013: sync:export, sync:apply, organizationRevision) into a
  state CRDT (tab_sync_model.py): every field is a register with a hybrid
  logical clock, a closed tab stays closed (only reopening it brings it
  back), order is a fractional key per section. Changes go out as frames on
  luma-coeditd's live channel (room "tabs") and as a durable copy a few
  seconds after the last change, so offline edits merge when a device comes
  back. Pages on this device (files, internal pages) stay local. Host
  release native56, engines native58 (x86) and native59 (ARM).

## 2026-11-27

- Typing into the address bar at an ordinary pace no longer selects the
  whole address after each character. The suggestions popover moved focus
  out of the field and back after the guard had cleared; the edit in
  progress is now restored on that focus-enter. Host release native55,
  engines native52 (x86) and native53 (ARM) unchanged.
- A playing video keeps the screen awake. Inside the Flatpak the engine's
  wake lock goes through the desktop portal's Inhibit (engine patch 0012),
  so the app needs no session manager access. Engines native56 (x86) and
  native57 (ARM).

## 2026-11-24

- Find on page in the page bar. Ctrl+F, or Find on page in the browser menu
  (the phone's ⋯ panel), turns the bar's row into the find field: the query,
  the engine's match count at its end ("2 of 4", "No matches"), Previous,
  Next and Close. It searches as you type; Enter and Shift+Enter step and
  wrap; Esc or Close clears the highlights and gives the page its focus back.
  A click into the page keeps it open; another tab, page or reload closes it.
  Engine patch 0010 puts the overlay's find channels into the bridge's
  implemented contract. The active match is scrolled clear of the page bar
  (on TV, into the middle of the screen); engine patch 0011 adds the match's
  rect to find:result. Host release native54, engines native52 (x86) and
  native53 (ARM).
- A channel the engine's bridge refuses (an engine without it) no longer stops
  the host: that one feature reports itself unavailable.
- The launcher opens the installer's repair window, named for the problem,
  when the signed installation needs repair.

## 2026-11-21

- Two open windows no longer rewrite each other's active tab in the shared
  workspace at frame rate (engine patch 0009); each pass also pushed a new
  sidebar state to every window. The engine sends a sidebar state only when it
  differs from the last one sent. Host release native48.

## 2026-11-20

- An idle window no longer redraws its chrome dozens of times per second. The
  sidebar publishes a state only when it differs from the last one, and sends
  a media stop only after an offer. The host drops a state equal to the last
  rendered one, renders the newest state at most once per frame from a single
  pending callback, and leaves the address text, pin button and connection
  icon alone when their values have not changed. A stop with nothing
  previewing no longer clears the preview.

## 2026-11-02

- The address bar handle shows only while the bar is hidden. It is drawn as a
  notch of the window's bottom frame: the frame's colour, inverted corners and
  no outline. Hiding the bar sinks it into the handle; revealing it rises back
  out. With animations disabled both happen at once.
- Sign-in no longer stalls at a passkey step. Chromium's passkey dialog is drawn
  on the hidden engine display, so the engine no longer advertises WebAuthn
  (`PublicKeyCredential` is undefined) and sites offer their other methods.
  Real passkey support returns when the host draws that dialog.

## 2026-10-08

- Restored the shared floating page toolbar, sidebar surfaces, address suggestions,
  downloads, sharing and Mini controls from the qualified native application.
  Native release 36 and independent app version 0.2.10.36 include the current
  pointer-and-rings artwork.
- Retained the Chromium engine, signed host service, application identity and
  profile paths. Added a regression covering bookmark and committed SQLite
  history preservation, including later changes inside the app profile.
