// SPDX-License-Identifier: Apache-2.0
// Copyright 2026 Murat Angin
// Wayland input-method v2. No keyboard grab, virtual key injection or text log.
#include "ime.h"
#include <ctype.h>
#include <errno.h>
#include <string.h>
#include <wayland-client.h>
typedef struct zwp_input_method_v2 IM;
static struct wl_display *display;
static struct wl_seat *seat;
static struct zwp_input_method_manager_v2 *mgr;
static IM *im;
static unsigned serial, epoch, active, hint, purpose, bad, mode, external;
static int context = -1;
static void activate(void *d, IM *i) {
  epoch++;
  context = -1;
  active = 1;
  purpose = hint = 0;
}
static void deactivate(void *d, IM *i) {
  epoch++;
  active = 0;
  context = -1;
}
static void text(void *d, IM *i, const char *s, uint32_t cursor,
                 uint32_t anchor) {
  // Keep only the spacing decision. Never copy surrounding text.
  if (cursor != anchor || cursor > strlen(s)) {
    context = 0;
    return;
  }
  if (!cursor) {
    context = 2;
    return;
  }
  unsigned char prev = s[cursor - 1];
  if (isspace(prev)) {
    context = cursor >= 2 && strchr(".!?", s[cursor - 2]) ? 2 : 0;
  } else if (strchr("([{/-_@", prev))
    context = 0;
  else
    context = strchr(".!?", prev) ? 3 : 1;
}
static void cause(void *d, IM *i, uint32_t c) {
  if (c == 1)
    external++;
}
static void content(void *d, IM *i, uint32_t h, uint32_t p) {
  hint = h;
  purpose = p;
}
static void done(void *d, IM *i) {
  serial++;
  // Plain text, free-form and name. Excludes passwords, PINs and terminals.
  mode = active && !(hint & 0xc0u) &&
         (purpose == 0 || purpose == 1 || purpose == 7);
}
static void unavailable(void *d, IM *i) { bad = 1; }
static const struct zwp_input_method_v2_listener listener = {
    activate, deactivate, text, cause, content, done, unavailable};
static void global(void *d, struct wl_registry *r, uint32_t id,
                   const char *iface, uint32_t v) {
  if (!seat && !strcmp(iface, "wl_seat"))
    seat = wl_registry_bind(r, id, &wl_seat_interface, 1);
  if (!mgr && !strcmp(iface, "zwp_input_method_manager_v2"))
    mgr = wl_registry_bind(r, id, &zwp_input_method_manager_v2_interface, 1);
}
static void removed(void *d, struct wl_registry *r, uint32_t id) {}
static const struct wl_registry_listener registry = {global, removed};
static int flush(void) {
  return (wl_display_flush(display) < 0 && errno != EAGAIN) ? -1 : 0;
}
int connect_ime(void) {
  display = wl_display_connect(NULL);
  if (!display)
    return -1;
  struct wl_registry *r = wl_display_get_registry(display);
  wl_registry_add_listener(r, &registry, NULL);
  if (wl_display_roundtrip(display) < 0 || !mgr || !seat)
    return -1;
  im = zwp_input_method_manager_v2_get_input_method(mgr, seat);
  zwp_input_method_v2_add_listener(im, &listener, NULL);
  if (wl_display_roundtrip(display) < 0 || bad)
    return -1;
  return wl_display_get_fd(display);
}
int dispatch(void) {
  return wl_display_dispatch(display) < 0 || bad || flush() < 0 ? -1 : 0;
}
int enabled(void) { return mode && !bad; }
unsigned session_id(void) { return epoch; }
unsigned changes(void) { return external; }
int prefix(void) { return context; }
int write_ime(unsigned session, const char *s, int pending) {
  if (!enabled() || session != epoch || strlen(s) > 120)
    return 0;
  if (pending)
    zwp_input_method_v2_set_preedit_string(im, s, (int)strlen(s),
                                           (int)strlen(s));
  else {
    zwp_input_method_v2_set_preedit_string(im, "", 0, 0);
    zwp_input_method_v2_commit_string(im, s);
    if (*s)
      context = 1;
  }
  zwp_input_method_v2_commit(im, serial);
  return !flush();
}
