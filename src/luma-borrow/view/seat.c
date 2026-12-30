/* SPDX-License-Identifier: Apache-2.0
 *
 * What the viewer's hands do, as events for the host. Positions are 1/256 logical pixels in the window
 * geometry. Wayland sends the same unit from the corner of the surface.
 */
#define _GNU_SOURCE
#include "view.h"

#include <linux/input-event-codes.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

#include "cursor-shape-v1-client-protocol.h"
#include "text-input-unstable-v3-client-protocol.h"
#include "viewporter-client-protocol.h"

#define TOUCHES 16
#define PRESSED 32

static struct
{
  struct wl_pointer *pointer;
  struct wl_keyboard *keyboard;
  struct wl_touch *touch;
  struct wp_cursor_shape_device_v1 *shape_device;
  struct zwp_text_input_v3 *text;
  uint32_t enter_serial, press_serial;

  Window *over;
  bool moved;
  wl_fixed_t x, y;
  uint32_t buttons[PRESSED];
  int n_buttons;
  uint32_t shape;
  struct wl_surface *cursor;
  struct wp_viewport *cursor_viewport;
  struct wl_buffer *cursor_buffer;
  int hot_x, hot_y;
  bool picture;

  struct { uint32_t time, source; wl_fixed_t dx, dy; int32_t v120_x, v120_y; bool stop, any; } axis;

  Window *keys_in, *told_focus;
  uint32_t keys[PRESSED];
  int n_keys;

  struct { bool used; int32_t id; Window *window; } touches[TOUCHES];

  struct { bool active, entered, enabled; Window *window; } field;
  uint32_t field_serial;
  struct { char commit[1001], preedit[1001]; int32_t begin, end; uint32_t before, after; bool has_commit, has_preedit, has_delete, had_preedit; } ime;
} seat;

static uint32_t
time_ms (void)
{
  return (uint32_t) (now_us () / 1000);
}

#define EVENT(size) uint8_t body[size]; Writer w = { body, 0, sizeof body }

static void
send_simple (uint8_t kind)
{
  EVENT (1);

  write_u8 (&w, kind);
  send_event (time_ms (), &w);
}

uint32_t
seat_serial (void)
{
  return seat.press_serial;
}

/* Pointer */

static void
flush_motion (void)
{
  if (seat.moved && seat.over)
    send_motion (seat.over->open.window, seat.x - seat.over->state.geometry_x * 256, seat.y - seat.over->state.geometry_y * 256);
  seat.moved = false;
}

static void
send_button (uint32_t time, uint32_t button, bool down)
{
  EVENT (6);

  write_u8 (&w, EVENT_BUTTON);
  write_u32 (&w, button);
  write_u8 (&w, down);
  send_event (time, &w);
}

static void
pointer_left (void)
{
  if (!seat.over)
    return;
  /* The compositor took the pointer, for a move or a menu of its own: nobody will report the release. */
  while (seat.n_buttons)
    send_button (time_ms (), seat.buttons[--seat.n_buttons], false);
  seat.over = NULL;
  seat.moved = false;
  send_simple (EVENT_LEAVE);
}

static void
apply_cursor (void)
{
  if (!seat.pointer || !seat.over)
    return;
  if (seat.picture)
    wl_pointer_set_cursor (seat.pointer, seat.enter_serial, seat.cursor, seat.hot_x, seat.hot_y);
  else if (!seat.shape)
    wl_pointer_set_cursor (seat.pointer, seat.enter_serial, NULL, 0, 0);
  else if (seat.shape_device)
    wp_cursor_shape_device_v1_set_shape (seat.shape_device, seat.enter_serial, seat.shape);
}

void
seat_cursor (uint32_t shape)
{
  /* Newer shapes than ours are an arrow. */
  seat.shape = shape > WP_CURSOR_SHAPE_DEVICE_V1_SHAPE_ZOOM_OUT ? WP_CURSOR_SHAPE_DEVICE_V1_SHAPE_DEFAULT : shape;
  seat.picture = false;
  apply_cursor ();
}

void
seat_cursor_picture (Reader *r)
{
  int width = read_u16 (r), height = read_u16 (r), hot_x = read_i16 (r), hot_y = read_i16 (r);
  uint32_t scale120 = read_u16 (r), length = read_u32 (r), size = (uint32_t) (width * height * 4);
  const uint8_t *pixels;
  struct wl_shm_pool *pool;
  uint8_t *to;
  int fd;

  if (width < 1 || width > 120 || height < 1 || height > 120 || scale120 < 30 || length != size ||
      !(pixels = read_bytes (r, length)))
    stop (EXIT_PROTOCOL, "cursor");
  fd = memfd_create ("cursor", MFD_CLOEXEC);
  if (fd < 0 || ftruncate (fd, (off_t) size) || (to = mmap (NULL, size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0)) == MAP_FAILED)
    stop (1, "buffer");
  memcpy (to, pixels, size);
  munmap (to, size);
  if (seat.cursor_buffer)
    wl_buffer_destroy (seat.cursor_buffer);
  pool = wl_shm_create_pool (view.shm, fd, (int32_t) size);
  seat.cursor_buffer = wl_shm_pool_create_buffer (pool, 0, width, height, width * 4, WL_SHM_FORMAT_ARGB8888);
  wl_shm_pool_destroy (pool);
  close (fd);
  if (!seat.cursor)
    {
      seat.cursor = wl_compositor_create_surface (view.compositor);
      seat.cursor_viewport = wp_viewporter_get_viewport (view.viewporter, seat.cursor);
    }
#define LOGICAL(v) (((v) * 120 + (int) scale120 / 2) / (int) scale120)
  wp_viewport_set_destination (seat.cursor_viewport, LOGICAL (width) ? LOGICAL (width) : 1, LOGICAL (height) ? LOGICAL (height) : 1);
  seat.hot_x = LOGICAL (hot_x);
  seat.hot_y = LOGICAL (hot_y);
#undef LOGICAL
  wl_surface_attach (seat.cursor, seat.cursor_buffer, 0, 0);
  wl_surface_damage_buffer (seat.cursor, 0, 0, width, height);
  wl_surface_commit (seat.cursor);
  seat.picture = true;
  apply_cursor ();
}

static void
pointer_enter (void *data, struct wl_pointer *p, uint32_t serial, struct wl_surface *surface, wl_fixed_t x, wl_fixed_t y)
{
  (void) data;
  (void) p;
  seat.enter_serial = serial;
  seat.over = window_of (surface);
  seat.x = x;
  seat.y = y;
  seat.moved = true;
  apply_cursor ();
}

static void
pointer_leave (void *data, struct wl_pointer *p, uint32_t serial, struct wl_surface *surface)
{
  (void) data, (void) p, (void) serial, (void) surface;
  pointer_left ();
}

static void
pointer_motion (void *data, struct wl_pointer *p, uint32_t time, wl_fixed_t x, wl_fixed_t y)
{
  (void) data, (void) p, (void) time;
  seat.x = x;
  seat.y = y;
  seat.moved = true;
}

static void
pointer_button (void *data, struct wl_pointer *p, uint32_t serial, uint32_t time, uint32_t button, uint32_t state)
{
  int i;

  (void) data;
  (void) p;
  if (!seat.over)
    return;
  flush_motion ();
  for (i = 0; i < seat.n_buttons && seat.buttons[i] != button; i++)
    ;
  if (state == WL_POINTER_BUTTON_STATE_PRESSED)
    {
      if (i < seat.n_buttons || i == PRESSED)
        return;
      seat.press_serial = serial;
      seat.buttons[seat.n_buttons++] = button;
    }
  else
    {
      if (i == seat.n_buttons)
        return;
      seat.buttons[i] = seat.buttons[--seat.n_buttons];
    }
  send_button (time, button, state == WL_POINTER_BUTTON_STATE_PRESSED);
}

static void
pointer_axis (void *data, struct wl_pointer *p, uint32_t time, uint32_t axis, wl_fixed_t value)
{
  (void) data;
  (void) p;
  seat.axis.time = time;
  seat.axis.any = true;
  if (axis == WL_POINTER_AXIS_VERTICAL_SCROLL)
    seat.axis.dy += value;
  else
    seat.axis.dx += value;
}

static void
pointer_frame (void *data, struct wl_pointer *p)
{
  EVENT (19);

  (void) data;
  (void) p;
  if (seat.axis.any && seat.over)
    {
      flush_motion ();
      write_u8 (&w, EVENT_AXIS);
      write_u8 (&w, (uint8_t) seat.axis.source);
      write_i32 (&w, seat.axis.dx);
      write_i32 (&w, seat.axis.dy);
      write_i32 (&w, seat.axis.v120_x);
      write_i32 (&w, seat.axis.v120_y);
      write_u8 (&w, seat.axis.stop);
      send_event (seat.axis.time, &w);
    }
  memset (&seat.axis, 0, sizeof seat.axis);
}

static void
pointer_axis_source (void *data, struct wl_pointer *p, uint32_t source)
{
  (void) data, (void) p;
  seat.axis.source = source < 4 ? source : 0;
}

static void
pointer_axis_stop (void *data, struct wl_pointer *p, uint32_t time, uint32_t axis)
{
  (void) data, (void) p, (void) axis;
  seat.axis.time = time;
  seat.axis.stop = seat.axis.any = true;
}

static void
pointer_axis_discrete (void *data, struct wl_pointer *p, uint32_t axis, int32_t discrete)
{
  (void) data, (void) p, (void) axis, (void) discrete;
}

static void
pointer_axis_value120 (void *data, struct wl_pointer *p, uint32_t axis, int32_t value)
{
  (void) data, (void) p;
  seat.axis.any = true;
  if (axis == WL_POINTER_AXIS_VERTICAL_SCROLL)
    seat.axis.v120_y += value;
  else
    seat.axis.v120_x += value;
}

static const struct wl_pointer_listener pointer_listener = {
  .enter = pointer_enter, .leave = pointer_leave, .motion = pointer_motion, .button = pointer_button, .axis = pointer_axis,
  .frame = pointer_frame, .axis_source = pointer_axis_source, .axis_stop = pointer_axis_stop,
  .axis_discrete = pointer_axis_discrete, .axis_value120 = pointer_axis_value120,
};

/* Keyboard */

static void
send_key (uint32_t time, uint32_t key, bool down)
{
  EVENT (6);

  write_u8 (&w, EVENT_KEY);
  write_u32 (&w, key);
  write_u8 (&w, down);
  send_event (time, &w);
}

static void
keyboard_keymap (void *data, struct wl_keyboard *k, uint32_t format, int32_t fd, uint32_t size)
{
  (void) data, (void) k, (void) format, (void) size;
  /* The host makes its own from names (wire.md). */
  close (fd);
}

static void
keyboard_enter (void *data, struct wl_keyboard *k, uint32_t serial, struct wl_surface *surface, struct wl_array *keys)
{
  (void) data, (void) k, (void) serial, (void) keys;
  seat.keys_in = window_of (surface);
}

static void
keyboard_leave (void *data, struct wl_keyboard *k, uint32_t serial, struct wl_surface *surface)
{
  (void) data, (void) k, (void) serial, (void) surface;
  while (seat.n_keys)
    send_key (time_ms (), seat.keys[--seat.n_keys], false);
  seat.keys_in = NULL;
}

static void flush_focus (void);

static void
keyboard_key (void *data, struct wl_keyboard *k, uint32_t serial, uint32_t time, uint32_t key, uint32_t state)
{
  int i;

  (void) data;
  (void) k;
  flush_focus ();
  if (!seat.keys_in)
    return;
  for (i = 0; i < seat.n_keys && seat.keys[i] != key; i++)
    ;
  if (state == WL_KEYBOARD_KEY_STATE_PRESSED)
    {
      if (i < seat.n_keys || i == PRESSED)
        return;
      seat.press_serial = serial;
      seat.keys[seat.n_keys++] = key;
      send_key (time, key, true);
    }
  else if (state == WL_KEYBOARD_KEY_STATE_RELEASED && i < seat.n_keys)
    {
      seat.keys[i] = seat.keys[--seat.n_keys];
      send_key (time, key, false);
    }
}

static void
keyboard_modifiers (void *data, struct wl_keyboard *k, uint32_t serial, uint32_t depressed, uint32_t latched, uint32_t locked, uint32_t group)
{
  EVENT (17);

  (void) data, (void) k, (void) serial;
  flush_focus ();
  write_u8 (&w, EVENT_MODIFIERS);
  write_u32 (&w, depressed);
  write_u32 (&w, latched);
  write_u32 (&w, locked);
  write_u32 (&w, group);
  send_event (time_ms (), &w);
}

static void
keyboard_repeat (void *data, struct wl_keyboard *k, int32_t rate, int32_t delay)
{
  /* The app repeats by itself. */
  (void) data, (void) k, (void) rate, (void) delay;
}

static const struct wl_keyboard_listener keyboard_listener = {
  keyboard_keymap, keyboard_enter, keyboard_leave, keyboard_key, keyboard_modifiers, keyboard_repeat,
};

/* Only what is true after a round of events counts: from one window of the app to the next is no loss. */
static void
flush_focus (void)
{
  EVENT (5);

  if (seat.keys_in == seat.told_focus)
    return;
  if (!seat.keys_in)
    send_simple (EVENT_DISMISS);
  seat.told_focus = seat.keys_in;
  write_u8 (&w, EVENT_FOCUS);
  write_u32 (&w, seat.keys_in ? seat.keys_in->open.window : 0);
  send_event (time_ms (), &w);
}

/* Touch */

static int
touch_find (int32_t id)
{
  for (int i = 0; i < TOUCHES; i++)
    if (seat.touches[i].used && seat.touches[i].id == id)
      return i;
  return -1;
}

static void
touch_down (void *data, struct wl_touch *t, uint32_t serial, uint32_t time, struct wl_surface *surface, int32_t id, wl_fixed_t x, wl_fixed_t y)
{
  Window *window = window_of (surface);
  EVENT (17);
  int i;

  (void) data;
  (void) t;
  for (i = 0; i < TOUCHES && seat.touches[i].used; i++)
    ;
  if (!window || i == TOUCHES || touch_find (id) >= 0)
    return;
  seat.press_serial = serial;
  seat.touches[i].used = true;
  seat.touches[i].id = id;
  seat.touches[i].window = window;
  write_u8 (&w, EVENT_TOUCH_DOWN);
  write_u32 (&w, window->open.window);
  write_i32 (&w, id);
  write_i32 (&w, x - window->state.geometry_x * 256);
  write_i32 (&w, y - window->state.geometry_y * 256);
  send_event (time, &w);
}

static void
touch_up (void *data, struct wl_touch *t, uint32_t serial, uint32_t time, int32_t id)
{
  int i = touch_find (id);
  EVENT (5);

  (void) data, (void) t, (void) serial;
  if (i < 0)
    return;
  seat.touches[i].used = false;
  write_u8 (&w, EVENT_TOUCH_UP);
  write_i32 (&w, id);
  send_event (time, &w);
}

static void
touch_motion (void *data, struct wl_touch *t, uint32_t time, int32_t id, wl_fixed_t x, wl_fixed_t y)
{
  int i = touch_find (id);
  EVENT (13);

  (void) data, (void) t;
  if (i < 0)
    return;
  write_u8 (&w, EVENT_TOUCH_MOVE);
  write_i32 (&w, id);
  write_i32 (&w, x - seat.touches[i].window->state.geometry_x * 256);
  write_i32 (&w, y - seat.touches[i].window->state.geometry_y * 256);
  send_event (time, &w);
}

static void
touch_frame (void *data, struct wl_touch *t)
{
  (void) data, (void) t;
}

static void
touch_cancel (void *data, struct wl_touch *t)
{
  (void) data, (void) t;
  for (int i = 0; i < TOUCHES; i++)
    seat.touches[i].used = false;
  send_simple (EVENT_TOUCH_CANCEL);
}

static void
touch_shape (void *data, struct wl_touch *t, int32_t id, wl_fixed_t major, wl_fixed_t minor)
{
  (void) data, (void) t, (void) id, (void) major, (void) minor;
}

static void
touch_orientation (void *data, struct wl_touch *t, int32_t id, wl_fixed_t orientation)
{
  (void) data, (void) t, (void) id, (void) orientation;
}

static const struct wl_touch_listener touch_listener = {
  touch_down, touch_up, touch_motion, touch_frame, touch_cancel, touch_shape, touch_orientation,
};

/* Input method */

static void
field_commit (void)
{
  zwp_text_input_v3_commit (seat.text);
  seat.field_serial++;
}

/* The field is offered to the input method while the app wants it and the keyboard is in one of its windows. */
static void
apply_field (void)
{
  bool on;

  if (!seat.text)
    return;
  on = seat.field.active && seat.field.entered;
  if (on == seat.field.enabled)
    return;
  if (on)
    zwp_text_input_v3_enable (seat.text);
  else
    zwp_text_input_v3_disable (seat.text);
  field_commit ();
  seat.field.enabled = on;
}

void
seat_text_input (Reader *r)
{
  Window *window = window_find (read_u32 (r));
  bool active = read_bool (r);
  uint32_t hint = read_u32 (r), purpose = read_u32 (r);
  int32_t x = read_i32 (r), y = read_i32 (r), width = read_i32 (r), height = read_i32 (r);

  if (r->bad)
    stop (EXIT_PROTOCOL, "text input");
  seat.field.active = active && window;
  if (!seat.text)
    return;
  apply_field ();
  if (!seat.field.enabled || !seat.field.active || !window)
    return;
  zwp_text_input_v3_set_content_type (seat.text, hint & 0x3ff, purpose <= 13 ? purpose : 0);
  if (x > -32768 && x < 32768 && y > -32768 && y < 32768 && width >= 0 && width < 32768 && height >= 0 && height < 32768)
    zwp_text_input_v3_set_cursor_rectangle (seat.text, x + window->state.geometry_x, y + window->state.geometry_y, width, height);
  field_commit ();
}

void
seat_text_around (Reader *r)
{
  static char text[4001];
  uint32_t cursor, anchor;

  read_text (r, text, 4000);
  cursor = read_u32 (r);
  anchor = read_u32 (r);
  if (r->bad || cursor > strlen (text) || anchor > strlen (text))
    stop (EXIT_PROTOCOL, "text around");
  if (!seat.text || !seat.field.enabled)
    return;
  zwp_text_input_v3_set_surrounding_text (seat.text, text, (int32_t) cursor, (int32_t) anchor);
  field_commit ();
}

static void
text_enter (void *data, struct zwp_text_input_v3 *t, struct wl_surface *surface)
{
  (void) data, (void) t;
  seat.field.entered = window_of (surface) != NULL;
  apply_field ();
}

static void
text_leave (void *data, struct zwp_text_input_v3 *t, struct wl_surface *surface)
{
  (void) data, (void) t, (void) surface;
  seat.field.entered = false;
  apply_field ();
}

static void
text_preedit (void *data, struct zwp_text_input_v3 *t, const char *text, int32_t begin, int32_t end)
{
  (void) data, (void) t;
  seat.ime.has_preedit = text && *text;
  snprintf (seat.ime.preedit, sizeof seat.ime.preedit, "%s", text ? text : "");
  seat.ime.begin = begin;
  seat.ime.end = end;
}

static void
text_commit (void *data, struct zwp_text_input_v3 *t, const char *text)
{
  (void) data, (void) t;
  seat.ime.has_commit = text && *text;
  snprintf (seat.ime.commit, sizeof seat.ime.commit, "%s", text ? text : "");
}

static void
text_delete (void *data, struct zwp_text_input_v3 *t, uint32_t before, uint32_t after)
{
  (void) data, (void) t;
  seat.ime.has_delete = before || after;
  seat.ime.before = before;
  seat.ime.after = after;
}

static void
text_done (void *data, struct zwp_text_input_v3 *t, uint32_t serial)
{
  static uint8_t body[1100];
  Writer w;

  (void) data, (void) t, (void) serial;
  flush_focus ();
  if (seat.ime.has_delete)
    {
      w = (Writer) { body, 0, sizeof body };
      write_u8 (&w, EVENT_DELETE);
      write_u32 (&w, seat.ime.before);
      write_u32 (&w, seat.ime.after);
      send_event (time_ms (), &w);
    }
  if (seat.ime.has_commit)
    {
      w = (Writer) { body, 0, sizeof body };
      write_u8 (&w, EVENT_COMMIT);
      write_text (&w, seat.ime.commit, 1000);
      send_event (time_ms (), &w);
    }
  if (seat.ime.has_preedit || seat.ime.had_preedit)
    {
      w = (Writer) { body, 0, sizeof body };
      write_u8 (&w, EVENT_PREEDIT);
      write_text (&w, seat.ime.has_preedit ? seat.ime.preedit : "", 1000);
      write_i32 (&w, seat.ime.has_preedit ? seat.ime.begin : 0);
      write_i32 (&w, seat.ime.has_preedit ? seat.ime.end : 0);
      send_event (time_ms (), &w);
    }
  seat.ime.had_preedit = seat.ime.has_preedit;
  seat.ime.has_delete = seat.ime.has_commit = seat.ime.has_preedit = false;
}

static const struct zwp_text_input_v3_listener text_listener = {
  .enter = text_enter, .leave = text_leave, .preedit_string = text_preedit, .commit_string = text_commit,
  .delete_surrounding_text = text_delete, .done = text_done,
};

/* Seat */

static void
capabilities (void *data, struct wl_seat *s, uint32_t what)
{
  (void) data;
  if ((what & WL_SEAT_CAPABILITY_POINTER) && !seat.pointer)
    {
      seat.pointer = wl_seat_get_pointer (s);
      wl_pointer_add_listener (seat.pointer, &pointer_listener, NULL);
      if (view.shapes)
        seat.shape_device = wp_cursor_shape_manager_v1_get_pointer (view.shapes, seat.pointer);
    }
  else if (!(what & WL_SEAT_CAPABILITY_POINTER) && seat.pointer)
    {
      pointer_left ();
      if (seat.shape_device)
        wp_cursor_shape_device_v1_destroy (seat.shape_device);
      wl_pointer_release (seat.pointer);
      seat.pointer = NULL;
      seat.shape_device = NULL;
    }
  if ((what & WL_SEAT_CAPABILITY_KEYBOARD) && !seat.keyboard)
    {
      seat.keyboard = wl_seat_get_keyboard (s);
      wl_keyboard_add_listener (seat.keyboard, &keyboard_listener, NULL);
    }
  else if (!(what & WL_SEAT_CAPABILITY_KEYBOARD) && seat.keyboard)
    {
      keyboard_leave (NULL, seat.keyboard, 0, NULL);
      wl_keyboard_release (seat.keyboard);
      seat.keyboard = NULL;
    }
  if ((what & WL_SEAT_CAPABILITY_TOUCH) && !seat.touch)
    {
      seat.touch = wl_seat_get_touch (s);
      wl_touch_add_listener (seat.touch, &touch_listener, NULL);
    }
  else if (!(what & WL_SEAT_CAPABILITY_TOUCH) && seat.touch)
    {
      touch_cancel (NULL, seat.touch);
      wl_touch_release (seat.touch);
      seat.touch = NULL;
    }
}

static void
seat_name (void *data, struct wl_seat *s, const char *name)
{
  (void) data, (void) s, (void) name;
}

static const struct wl_seat_listener seat_listener = { capabilities, seat_name };

void
seat_init (void)
{
  seat.shape = WP_CURSOR_SHAPE_DEVICE_V1_SHAPE_DEFAULT;
  if (!view.seat)
    return;
  wl_seat_add_listener (view.seat, &seat_listener, NULL);
  if (view.text_inputs)
    {
      seat.text = zwp_text_input_manager_v3_get_text_input (view.text_inputs, view.seat);
      zwp_text_input_v3_add_listener (seat.text, &text_listener, NULL);
    }
}

void
seat_flush (void)
{
  flush_motion ();
  flush_focus ();
}

void
seat_window_gone (Window *window)
{
  if (seat.over == window)
    pointer_left ();
  for (int i = 0; i < TOUCHES; i++)
    if (seat.touches[i].used && seat.touches[i].window == window)
      seat.touches[i].used = false;
  if (seat.keys_in == window)
    seat.keys_in = NULL;
  if (seat.told_focus == window)
    seat.told_focus = NULL;
}
