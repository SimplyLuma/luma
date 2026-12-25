/* SPDX-License-Identifier: Apache-2.0 */
#define _GNU_SOURCE
#include "view.h"

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include "cursor-shape-v1-client-protocol.h"
#include "fractional-scale-v1-client-protocol.h"
#include "idle-inhibit-unstable-v1-client-protocol.h"
#include "text-input-unstable-v3-client-protocol.h"
#include "viewporter-client-protocol.h"
#include "xdg-shell-client-protocol.h"
#include "xdg-toplevel-tag-v1-client-protocol.h"

#define PEER_FD 3

View view = { .fd = PEER_FD, .refresh_mhz = 60000 };

int64_t
now_us (void)
{
  struct timespec t;

  clock_gettime (CLOCK_MONOTONIC, &t);
  return t.tv_sec * INT64_C (1000000) + t.tv_nsec / 1000;
}

void
stop (int code, const char *why)
{
  fprintf (stderr, "luma-borrow-view: %s\n", why);
  exit (code);
}

/* To luma-borrowd */

static void
send_packet (const void *head, size_t n, const Writer *body)
{
  struct iovec io[2] = { { (void *) head, n }, { body ? body->p : NULL, body ? body->n : 0 } };
  struct msghdr m = { .msg_iov = io, .msg_iovlen = 2 };

  while (sendmsg (view.fd, &m, MSG_NOSIGNAL) < 0)
    {
      struct pollfd p = { view.fd, POLLOUT, 0 };

      if (errno == EINTR)
        continue;
      /* A luma-borrowd that does not read for so long is broken. */
      if (errno != EAGAIN || poll (&p, 1, 5000) <= 0)
        exit (0);
    }
}

void
send_control (uint16_t type, const Writer *body)
{
  uint8_t head[3] = { 'c', (uint8_t) type, (uint8_t) (type >> 8) };

  send_packet (head, 3, body);
}

void
send_event (uint32_t time_ms, const Writer *event)
{
  uint8_t head[5] = { 'e', (uint8_t) time_ms, (uint8_t) (time_ms >> 8), (uint8_t) (time_ms >> 16), (uint8_t) (time_ms >> 24) };

  if (view.trace)
    fprintf (stderr, "VIEW event kind=%u t=%lld\n", event->p[0], (long long) now_us ());
  send_packet (head, 5, event);
}

void
send_motion (uint32_t window, wl_fixed_t x, wl_fixed_t y)
{
  uint8_t packet[13] = { 'm' };
  Writer w = { packet, 1, sizeof packet };

  write_u32 (&w, window);
  write_i32 (&w, x);
  write_i32 (&w, y);
  send_packet (packet, w.n, NULL);
}

/* From luma-borrowd */

static void
control (Reader *r)
{
  static WindowOpen open;
  static WindowState state;
  static char title[513];
  uint16_t type = read_u16 (r);
  uint32_t id, v[4];

  switch (type)
    {
    case MSG_WINDOW_OPEN:
      if (!read_window_open (r, &open))
        stop (EXIT_PROTOCOL, "WindowOpen");
      window_open (&open);
      break;
    case MSG_WINDOW_STATE:
      if (!read_window_state (r, &state))
        stop (EXIT_PROTOCOL, "WindowState");
      window_state (&state);
      break;
    case MSG_WINDOW_TITLE:
      id = read_u32 (r);
      read_text (r, title, 512);
      if (!r->bad)
        window_title (id, title);
      break;
    case MSG_WINDOW_LIMITS:
      id = read_u32 (r);
      for (int i = 0; i < 4; i++)
        v[i] = read_u32 (r);
      if (!r->bad)
        window_limits (id, v);
      break;
    case MSG_WINDOW_ASK:
      id = read_u32 (r);
      v[0] = read_enum (r, 9);
      v[1] = read_u32 (r);
      if (!r->bad)
        window_ask (id, v[0], v[1]);
      break;
    case MSG_WINDOW_CLOSED:
      id = read_u32 (r);
      if (!r->bad)
        window_closed (id);
      break;
    case MSG_WINDOW_AWAKE:
      id = read_u32 (r);
      v[0] = read_bool (r);
      if (!r->bad)
        window_awake (id, v[0]);
      break;
    case MSG_CURSOR:
      v[0] = read_u32 (r);
      if (!r->bad)
        seat_cursor (v[0]);
      break;
    case MSG_CURSOR_PICTURE: seat_cursor_picture (r); break;
    case MSG_TEXT_INPUT: seat_text_input (r); break;
    case MSG_TEXT_AROUND: seat_text_around (r); break;
    case MSG_DRAG: case MSG_SESSION_STATE: break;
    default:
      if (!(type & 0x8000))
        stop (EXIT_PROTOCOL, "message");
    }
  if (r->bad)
    stop (EXIT_PROTOCOL, "short message");
}

static void
pixels (Reader *r, int fd)
{
  PixelStream head;
  const uint8_t *data;
  struct stat st;
  int seals;

  if (!read_pixel_stream (r, &head) || head.length > LBP_MAX_CODED)
    stop (EXIT_PROTOCOL, "PixelStream");
  if (fd < 0)
    {
      if (r->left != head.length)
        stop (EXIT_PROTOCOL, "picture length");
      pixels_message (&head, r->p);
      return;
    }
  /* It must not shrink or change while it is read. */
  seals = fcntl (fd, F_GET_SEALS);
  if (r->left || fstat (fd, &st) || st.st_size != (off_t) head.length || seals < 0 ||
      (seals & (F_SEAL_SHRINK | F_SEAL_WRITE)) != (F_SEAL_SHRINK | F_SEAL_WRITE))
    stop (EXIT_PROTOCOL, "picture file");
  data = mmap (NULL, head.length, PROT_READ, MAP_PRIVATE, fd, 0);
  if (data == MAP_FAILED)
    stop (1, "memory");
  pixels_message (&head, data);
  munmap ((void *) data, head.length);
}

/* One packet. False: none is there. */
static bool
receive (void)
{
  static uint8_t packet[PACKET_MAX + 1];
  union { struct cmsghdr head; char space[CMSG_SPACE (sizeof (int) * 4)]; } control_data;
  struct iovec io = { packet, sizeof packet };
  struct msghdr m = { .msg_iov = &io, .msg_iovlen = 1, .msg_control = &control_data, .msg_controllen = sizeof control_data };
  ssize_t n = recvmsg (view.fd, &m, MSG_DONTWAIT | MSG_CMSG_CLOEXEC);
  int fds[4], n_fds = 0;
  Reader r;

  if (n < 0)
    {
      if (errno == EAGAIN || errno == EINTR)
        return false;
      exit (0);
    }
  if (!n)
    exit (0);
  for (struct cmsghdr *c = CMSG_FIRSTHDR (&m); c; c = CMSG_NXTHDR (&m, c))
    if (c->cmsg_level == SOL_SOCKET && c->cmsg_type == SCM_RIGHTS)
      {
        n_fds = (int) ((c->cmsg_len - CMSG_LEN (0)) / sizeof (int));
        n_fds = n_fds > 4 ? 4 : n_fds;
        memcpy (fds, CMSG_DATA (c), (size_t) n_fds * sizeof (int));
      }
  if (m.msg_flags & (MSG_TRUNC | MSG_CTRUNC) || n > PACKET_MAX || n_fds > 1)
    stop (EXIT_PROTOCOL, "packet");
  r = (Reader) { packet + 1, (size_t) n - 1, false };
  if (n_fds && packet[0] != 'p')
    stop (EXIT_PROTOCOL, "unexpected file");
  switch (packet[0])
    {
    case 'c': control (&r); break;
    case 'p': pixels (&r, n_fds ? fds[0] : -1); break;
    default: stop (EXIT_PROTOCOL, "lane");
    }
  if (n_fds)
    close (fds[0]);
  return true;
}

/* Wayland */

static void
ping (void *data, struct xdg_wm_base *base, uint32_t serial)
{
  (void) data;
  xdg_wm_base_pong (base, serial);
}

static const struct xdg_wm_base_listener wm_base_listener = { ping };

static void
output_mode (void *data, struct wl_output *output, uint32_t flags, int32_t width, int32_t height, int32_t refresh)
{
  static bool any;

  (void) data, (void) output, (void) width, (void) height;
  if (!(flags & WL_OUTPUT_MODE_CURRENT) || refresh < 1000 || refresh > 1000000)
    return;
  if (!any || (uint32_t) refresh > view.refresh_mhz)
    view.refresh_mhz = (uint32_t) refresh;
  any = true;
}

static void output_geometry (void *d, struct wl_output *o, int32_t x, int32_t y, int32_t w, int32_t h, int32_t s, const char *a, const char *b, int32_t t)
{ (void) d, (void) o, (void) x, (void) y, (void) w, (void) h, (void) s, (void) a, (void) b, (void) t; }
static void output_done (void *d, struct wl_output *o) { (void) d, (void) o; }
static void output_scale (void *d, struct wl_output *o, int32_t s) { (void) d, (void) o, (void) s; }
static void output_name (void *d, struct wl_output *o, const char *n) { (void) d, (void) o, (void) n; }

static const struct wl_output_listener output_listener = { output_geometry, output_mode, output_done, output_scale, output_name, output_name };

static void
global (void *data, struct wl_registry *registry, uint32_t name, const char *interface, uint32_t version)
{
  static int n_outputs;

  (void) data;
#define BIND(field, type, most) \
  if (!view.field && !strcmp (interface, type##_interface.name)) \
    { view.field = wl_registry_bind (registry, name, &type##_interface, version < (most) ? version : (most)); return; }
  BIND (compositor, wl_compositor, 6)
  BIND (subcompositor, wl_subcompositor, 1)
  BIND (shm, wl_shm, 1)
  BIND (seat, wl_seat, 8)
  BIND (wm_base, xdg_wm_base, 6)
  BIND (viewporter, wp_viewporter, 1)
  BIND (fractions, wp_fractional_scale_manager_v1, 1)
  BIND (shapes, wp_cursor_shape_manager_v1, 1)
  BIND (tags, xdg_toplevel_tag_manager_v1, 1)
  BIND (inhibit, zwp_idle_inhibit_manager_v1, 1)
  BIND (text_inputs, zwp_text_input_manager_v3, 1)
#undef BIND
  if (!strcmp (interface, wl_output_interface.name) && n_outputs < 8)
    {
      struct wl_output *o = wl_registry_bind (registry, name, &wl_output_interface, version < 4 ? version : 4);

      wl_output_add_listener (o, &output_listener, NULL);
      view.outputs[n_outputs++] = o;
    }
}

static void
global_gone (void *data, struct wl_registry *registry, uint32_t name)
{
  (void) data, (void) registry, (void) name;
}

static const struct wl_registry_listener registry_listener = { global, global_gone };

int
main (void)
{
  struct pollfd fds[2];
  int type = 0;
  socklen_t size = sizeof type;

  view.trace = getenv ("LUMA_BORROW_TRACE") != NULL;
  view.session = getenv ("LUMA_BORROW_SESSION");
  if (!view.session)
    view.session = "";
  if (getsockopt (view.fd, SOL_SOCKET, SO_TYPE, &type, &size) || type != SOCK_SEQPACKET)
    stop (2, "fd 3 is no seqpacket socket; luma-borrowd starts this program");
  wl_list_init (&view.windows);
  wl_list_init (&view.surfaces);
  view.display = wl_display_connect (NULL);
  if (!view.display)
    stop (2, "no Wayland");
  view.registry = wl_display_get_registry (view.display);
  wl_registry_add_listener (view.registry, &registry_listener, NULL);
  wl_display_roundtrip (view.display);
  if (!view.compositor || !view.subcompositor || !view.shm || !view.wm_base || !view.viewporter)
    stop (2, "the compositor lacks something");
  xdg_wm_base_add_listener (view.wm_base, &wm_base_listener, NULL);
  seat_init ();
  wl_display_roundtrip (view.display);
  view.decoder = lbp_decoder_new (0);
  if (!view.decoder)
    stop (1, "memory");
  if (!sandbox_enter ())
    stop (3, "no sandbox");

  fds[0] = (struct pollfd) { wl_display_get_fd (view.display), POLLIN, 0 };
  fds[1] = (struct pollfd) { view.fd, POLLIN, 0 };
  for (;;)
    {
      while (wl_display_prepare_read (view.display))
        if (wl_display_dispatch_pending (view.display) < 0)
          stop (4, "Wayland");
      seat_flush ();
      windows_tick ();
      fds[0].events = POLLIN;
      if (wl_display_flush (view.display) < 0)
        {
          if (errno != EAGAIN)
            {
              wl_display_cancel_read (view.display);
              wl_display_dispatch (view.display);
              fprintf (stderr, "luma-borrow-view: Wayland error %d\n", wl_display_get_error (view.display));
              return 4;
            }
          fds[0].events |= POLLOUT;
        }
      if (poll (fds, 2, windows_timeout ()) < 0 && errno != EINTR)
        stop (4, "poll");
      if (fds[0].revents & POLLIN)
        {
          if (wl_display_read_events (view.display) < 0)
            stop (4, "Wayland");
        }
      else
        wl_display_cancel_read (view.display);
      if (fds[0].revents & (POLLHUP | POLLERR))
        return 4;
      if (wl_display_dispatch_pending (view.display) < 0)
        stop (4, "Wayland");
      seat_flush ();
      /* Everything that is there, so that of two complete states only the newer costs a frame of the screen. */
      if (fds[1].revents)
        for (int i = 0; i < 64 && receive (); i++)
          ;
    }
}
