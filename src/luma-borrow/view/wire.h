/* SPDX-License-Identifier: Apache-2.0
 *
 * The part of the wire format (docs/borrow/wire.md, src/luma-borrow/proto) that a viewer's windows need.
 * The crate is the definition; tests/test-wire.c reads its golden files.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define PACKET_MAX (128 * 1024)
#define INLINE_MAX (64 * 1024)
#define SURFACES_MAX 256

enum { KIND_TOPLEVEL = 0, KIND_DIALOG = 1, KIND_POPUP = 2 };
enum { LANE_PIXELS = 0, LANE_SCENE = 1, LANE_VIDEO = 2 };
enum { ASK_MOVE, ASK_RESIZE, ASK_MENU, ASK_MINIMIZE, ASK_MAXIMIZE, ASK_UNMAXIMIZE, ASK_FULLSCREEN, ASK_UNFULLSCREEN, ASK_TOGGLE_MAXIMIZE };

enum
{
  MSG_WINDOW_CONFIGURE = 0x0205, MSG_WORK_AREA = 0x0206, MSG_WINDOW_CLOSE = 0x0207, MSG_FRAME_SHOWN = 0x0208,
  MSG_REFRESH = 0x0209,
  MSG_WINDOW_OPEN = 0x0305, MSG_WINDOW_TITLE = 0x0306, MSG_WINDOW_LIMITS = 0x0307, MSG_WINDOW_ASK = 0x0308,
  MSG_WINDOW_CLOSED = 0x0309, MSG_WINDOW_STATE = 0x030a, MSG_CURSOR = 0x030b, MSG_DRAG = 0x030c,
  MSG_SESSION_STATE = 0x030d, MSG_CURSOR_PICTURE = 0x030e, MSG_TEXT_INPUT = 0x030f, MSG_TEXT_AROUND = 0x0310,
  MSG_WINDOW_AWAKE = 0x0311,
};

enum
{
  EVENT_LEAVE = 1, EVENT_BUTTON = 2, EVENT_AXIS = 3, EVENT_FOCUS = 4, EVENT_KEY = 5, EVENT_MODIFIERS = 6,
  EVENT_TOUCH_DOWN = 7, EVENT_TOUCH_MOVE = 8, EVENT_TOUCH_UP = 9, EVENT_TOUCH_CANCEL = 10, EVENT_DISMISS = 11,
  EVENT_COMMIT = 12, EVENT_PREEDIT = 13, EVENT_DELETE = 14,
};

/* Reading: after the first mistake everything is 0 and `bad` stays. */
typedef struct { const uint8_t *p; size_t left; bool bad; } Reader;

uint8_t read_u8 (Reader *r);
uint16_t read_u16 (Reader *r);
uint32_t read_u32 (Reader *r);
uint64_t read_u64 (Reader *r);
static inline int32_t read_i32 (Reader *r) { return (int32_t) read_u32 (r); }
static inline int16_t read_i16 (Reader *r) { return (int16_t) read_u16 (r); }
bool read_bool (Reader *r);
uint8_t read_enum (Reader *r, uint8_t values);
const uint8_t *read_bytes (Reader *r, size_t n);
/* UTF-8 of at most `limit` bytes into `out`, which holds limit + 1. */
void read_text (Reader *r, char *out, size_t limit);

typedef struct { uint8_t *p; size_t n, size; } Writer;
void write_u8 (Writer *w, uint8_t v);
void write_u16 (Writer *w, uint16_t v);
void write_u32 (Writer *w, uint32_t v);
static inline void write_i32 (Writer *w, int32_t v) { write_u32 (w, (uint32_t) v); }
void write_text (Writer *w, const char *text, size_t limit);

typedef struct { uint32_t window, parent; uint8_t kind; char app_id[256], title[513]; } WindowOpen;
typedef struct { uint32_t surface, frame; uint8_t lane; int32_t x, y; uint32_t width, height; } SurfaceState;
typedef struct
{
  uint32_t window, frame;
  int32_t x, y;
  uint32_t width, height;
  int32_t geometry_x, geometry_y;
  uint32_t n_surfaces;
  SurfaceState surfaces[SURFACES_MAX];
} WindowState;
typedef struct { uint32_t surface, frame, base, input, width, height, length; } PixelStream;
typedef struct { uint32_t surface, frame; uint16_t part, parts; bool key; uint8_t codec; uint64_t time_us; uint32_t length; const uint8_t *data; } VideoPart;

bool read_window_open (Reader *r, WindowOpen *out);
bool read_window_state (Reader *r, WindowState *out);
bool read_pixel_stream (Reader *r, PixelStream *out);
bool read_video_part (Reader *r, VideoPart *out);
bool valid_utf8 (const uint8_t *p, size_t n);
