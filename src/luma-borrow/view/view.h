/* SPDX-License-Identifier: Apache-2.0
 *
 * luma-borrow-view: the windows of one borrowed session (docs/borrow/view.md).
 *
 *   main.c     the socket, the loop, what a message does
 *   picture.c  frames of a surface: buffers shared with the compositor, bases, damage
 *   window.c   toplevels, dialogs and popups; when a state is complete it is shown
 *   seat.c     pointer, keyboard, touch, input method
 *   sandbox.c
 *
 * A lane turns bytes into a Frame of a Surface. Everything after that is the same for all lanes.
 */
#pragma once

#include "luma-borrow-pixels.h"
#include "wire.h"

#include <stdio.h>
#include <wayland-client.h>

typedef struct Window Window;
typedef struct Surface Surface;

/* One picture in a buffer the compositor reads. */
typedef struct Frame
{
  struct wl_list link; /* Surface.frames, oldest first */
  Surface *surface;
  uint32_t number, base;
  /* What differs from the base; all of it when there is none. */
  LbpRect changed;
  int width, height, stride;
  uint8_t *pixels; /* NULL: only the damage is remembered */
  size_t size;
  struct wl_buffer *buffer;
  bool busy; /* the compositor reads it */
  bool asked_shown; /* the host was told that it is shown: it may be a base */
} Frame;

/* A picture of the host in a window; known by its id before its window names it. */
struct Surface
{
  struct wl_list link; /* view.surfaces */
  uint32_t id;
  Window *window;
  struct wl_list frames;
  uint32_t newest_base, shown;
  struct wl_list spare; /* Frames whose buffers can be used again */
  int n_spare;
  /* Wayland objects while it is in the tree of a window. `root`: it is the window's own surface. */
  struct wl_surface *wl;
  struct wl_subsurface *sub;
  struct wp_viewport *viewport;
  bool seen, asked;
};

struct Window
{
  struct wl_list link; /* view.windows, parents first */
  WindowOpen open;
  uint32_t min_width, min_height, max_width, max_height;
  struct wl_surface *wl;
  struct wp_viewport *viewport;
  struct wp_fractional_scale_v1 *fraction;
  struct xdg_surface *xdg;
  struct xdg_toplevel *toplevel;
  struct xdg_popup *popup;
  struct zwp_idle_inhibitor_v1 *inhibitor;
  struct wl_callback *callback;
  Surface *root;
  /* `state` is on the screen, `waiting` is not complete yet. */
  WindowState state, waiting;
  bool has_state, has_waiting, configured, awake;
  uint32_t shown; /* told to the host when `callback` comes; 0: nothing */
  int64_t shown_at;
  /* What the compositor wants. The answer to a size is the first picture that has it. */
  struct { uint32_t serial; int width, height; int64_t at; } asks[16];
  int n_asks;
  struct { int width, height; uint32_t states; } next;
  int bound_width, bound_height;
  struct { int width, height; uint32_t states, scale120; } told;
  uint32_t scale120;
  struct { int32_t x, y; uint32_t width, height; } place;
};

typedef struct
{
  int fd;
  struct wl_display *display;
  struct wl_registry *registry;
  struct wl_compositor *compositor;
  struct wl_subcompositor *subcompositor;
  struct wl_shm *shm;
  struct wl_seat *seat;
  struct wl_output *outputs[8];
  struct xdg_wm_base *wm_base;
  struct xdg_toplevel_tag_manager_v1 *tags;
  struct wp_viewporter *viewporter;
  struct wp_fractional_scale_manager_v1 *fractions;
  struct wp_cursor_shape_manager_v1 *shapes;
  struct zwp_idle_inhibit_manager_v1 *inhibit;
  struct zwp_text_input_manager_v3 *text_inputs;
  struct wl_list windows, surfaces;
  LbpDecoder *decoder;
  const char *session;
  uint32_t refresh_mhz;
  bool trace;
} View;
extern View view;

int64_t now_us (void);
/* Ends the program: the other side broke the protocol, or something here failed. */
void stop (int code, const char *why) __attribute__ ((noreturn));
#define EXIT_PROTOCOL 70

/* main.c */
void send_control (uint16_t type, const Writer *body);
void send_event (uint32_t time_ms, const Writer *event);
void send_motion (uint32_t window, wl_fixed_t x, wl_fixed_t y);

/* picture.c */
Surface *surface_get (uint32_t id, bool create);
void surface_free (Surface *surface);

Frame *surface_frame (Surface *surface, uint32_t number);
/* A buffer for a new frame; its number and changes are the lane's. */
Frame *frame_new (Surface *surface, int width, int height);
void frame_drop (Frame *frame);
void surface_tidy (Surface *surface);
/* Attaches a frame with the damage since the one shown before. */
void surface_attach (Surface *surface, struct wl_surface *wl, Frame *frame);
void pixels_message (const PixelStream *head, const uint8_t *data);

/* window.c */
void window_open (const WindowOpen *open);
void window_title (uint32_t id, const char *title);
void window_limits (uint32_t id, const uint32_t limits[4]);
void window_ask (uint32_t id, uint32_t ask, uint32_t value);
void window_awake (uint32_t id, bool awake);
void window_closed (uint32_t id);
void window_state (const WindowState *state);
/* A frame of the surface arrived. */
void window_frame_arrived (Surface *surface);
Window *window_find (uint32_t id);
Window *window_of (struct wl_surface *wl);
void windows_tick (void);
int windows_timeout (void);

/* seat.c */
void seat_init (void);
void seat_flush (void);
void seat_window_gone (Window *window);
void seat_cursor (uint32_t shape);
void seat_cursor_picture (Reader *r);
void seat_text_input (Reader *r);
void seat_text_around (Reader *r);
uint32_t seat_serial (void);

/* sandbox.c */
bool sandbox_enter (void);
