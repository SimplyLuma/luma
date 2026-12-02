/* SPDX-License-Identifier: Apache-2.0 */
#include "lhrv-clipfmt.h"

#include <string.h>
#include <freerdp/channels/cliprdr.h>
#include <freerdp/utils/cliprdr_utils.h>

static void
test_text (void)
{
  const char *in = "héllo\nwörld 🌍\n";
  GBytes *u = lhrv_clip_utf16_from_utf8 (in, -1);
  gsize n;
  const guint8 *d = g_bytes_get_data (u, &n);
  /* CRLF, UTF-16LE, NUL-terminated: "h" = 68 00, \r\n present, ends 00 00 */
  g_assert_cmpuint (d[0], ==, 'h');
  g_assert_cmpuint (d[1], ==, 0);
  g_assert_cmpuint (d[n - 1], ==, 0);
  g_assert_cmpuint (d[n - 2], ==, 0);
  g_assert_cmpuint (d[10], ==, '\r');
  g_assert_cmpuint (d[12], ==, '\n');
  char *back = lhrv_clip_utf8_from_utf16 (d, n);
  g_assert_cmpstr (back, ==, in);
  g_free (back);
  /* data after the terminator is ignored; an odd trailing byte too */
  guint8 junk[] = { 'a', 0, 0, 0, 'b', 0, 'c' };
  back = lhrv_clip_utf8_from_utf16 (junk, sizeof junk);
  g_assert_cmpstr (back, ==, "a");
  g_free (back);
  /* existing CRLF stays single */
  GBytes *u2 = lhrv_clip_utf16_from_utf8 ("a\r\nb", -1);
  g_assert_cmpuint (g_bytes_get_size (u2), ==, 5 * 2);
  g_bytes_unref (u2);
  g_bytes_unref (u);
}

static void
test_html (void)
{
  const char *frag = "<b>bold</b> &amp; text";
  GBytes *cf = lhrv_clip_cfhtml_from_html (frag, strlen (frag));
  gsize n;
  const char *s = g_bytes_get_data (cf, &n);
  g_assert_true (g_str_has_prefix (s, "Version:0.9\r\nStartHTML:"));
  /* offsets point where they claim */
  const char *sf = strstr (s, "StartFragment:");
  const char *ef = strstr (s, "EndFragment:");
  long a = strtol (sf + 14, NULL, 10), b = strtol (ef + 12, NULL, 10);
  g_assert_cmpint (b - a, ==, (long) strlen (frag));
  g_assert_cmpint (memcmp (s + a, frag, strlen (frag)), ==, 0);
  char *html = lhrv_clip_html_from_cfhtml ((const guint8 *) s, n);
  g_assert_nonnull (strstr (html, frag));
  g_assert_true (g_str_has_prefix (html, "<html>"));
  g_free (html);
  g_bytes_unref (cf);

  /* a whole document is carried as is */
  const char *doc = "<html><body><p>x</p></body></html>";
  cf = lhrv_clip_cfhtml_from_html (doc, strlen (doc));
  html = lhrv_clip_html_from_cfhtml (g_bytes_get_data (cf, NULL), g_bytes_get_size (cf));
  g_assert_cmpstr (html, ==, doc);
  g_free (html);
  g_bytes_unref (cf);

  /* Windows-style input with StartHTML:-1 falls back to the fragment */
  const char *win = "Version:1.0\r\nStartHTML:-1\r\nEndHTML:-1\r\nStartFragment:0000000089\r\n"
                    "EndFragment:0000000098\r\n<i>italic</i>";
  html = lhrv_clip_html_from_cfhtml ((const guint8 *) win, strlen (win) + 1);
  g_assert_cmpstr (html, ==, "<i>italic");
  g_free (html);
  /* no header: passes through */
  html = lhrv_clip_html_from_cfhtml ((const guint8 *) "<p>raw</p>", 10);
  g_assert_cmpstr (html, ==, "<p>raw</p>");
  g_free (html);
}

static GdkTexture *
make_texture (int w, int h)
{
  guint8 *px = g_malloc (w * h * 4);
  for (int y = 0; y < h; y++)
    for (int x = 0; x < w; x++)
      {
        guint8 *p = px + (y * w + x) * 4;
        p[0] = x * 10; p[1] = y * 20; p[2] = 200; p[3] = 255; /* B G R A */
      }
  GBytes *b = g_bytes_new_take (px, w * h * 4);
  GdkTexture *t = gdk_memory_texture_new (w, h, GDK_MEMORY_B8G8R8A8, b, w * 4);
  g_bytes_unref (b);
  return t;
}

static void
assert_same_pixels (GdkTexture *a, GdkTexture *b)
{
  int w = gdk_texture_get_width (a), h = gdk_texture_get_height (a);
  g_assert_cmpint (gdk_texture_get_width (b), ==, w);
  g_assert_cmpint (gdk_texture_get_height (b), ==, h);
  guint8 *pa = g_malloc (w * h * 4), *pb = g_malloc (w * h * 4);
  GdkTextureDownloader *d = gdk_texture_downloader_new (a);
  gdk_texture_downloader_set_format (d, GDK_MEMORY_B8G8R8A8);
  gdk_texture_downloader_download_into (d, pa, w * 4);
  gdk_texture_downloader_set_texture (d, b);
  gdk_texture_downloader_download_into (d, pb, w * 4);
  gdk_texture_downloader_free (d);
  g_assert_cmpmem (pa, w * h * 4, pb, w * h * 4);
  g_free (pa);
  g_free (pb);
}

static void
test_dib (void)
{
  GdkTexture *t = make_texture (7, 5);
  GBytes *dib = lhrv_clip_dib_from_texture (t);
  gsize n;
  const guint8 *d = g_bytes_get_data (dib, &n);
  g_assert_cmpuint (n, ==, 40 + 7 * 5 * 4);
  g_assert_cmpuint (d[0], ==, 40);
  g_assert_cmpuint (d[14], ==, 32);
  /* bottom-up: the first stored row is the last image row (y = 4 -> G = 80) */
  g_assert_cmpuint (d[40 + 1], ==, 80);
  GdkTexture *back = lhrv_clip_texture_from_dib (d, n);
  g_assert_nonnull (back);
  assert_same_pixels (t, back);
  g_object_unref (back);

  /* 24 bpp top-down with row padding */
  guint8 dib24[40 + 2 * 8];
  memset (dib24, 0, sizeof dib24);
  dib24[0] = 40;
  dib24[4] = 2;
  gint32 neg = -2;
  memcpy (dib24 + 8, &neg, 4);
  dib24[12] = 1;
  dib24[14] = 24;
  guint8 rows[] = { 1, 2, 3, 4, 5, 6, 0, 0, 7, 8, 9, 10, 11, 12, 0, 0 };
  memcpy (dib24 + 40, rows, sizeof rows);
  back = lhrv_clip_texture_from_dib (dib24, sizeof dib24);
  g_assert_nonnull (back);
  guint8 out[16];
  GdkTextureDownloader *dl = gdk_texture_downloader_new (back);
  gdk_texture_downloader_set_format (dl, GDK_MEMORY_B8G8R8A8);
  gdk_texture_downloader_download_into (dl, out, 8);
  gdk_texture_downloader_free (dl);
  guint8 want[] = { 1, 2, 3, 255, 4, 5, 6, 255, 7, 8, 9, 255, 10, 11, 12, 255 };
  g_assert_cmpmem (out, 16, want, 16);
  g_object_unref (back);

  /* truncated / unsupported input is refused, never read past the end */
  g_assert_null (lhrv_clip_texture_from_dib (d, 39));
  g_assert_null (lhrv_clip_texture_from_dib (d, n - 1));
  guint8 bad[40];
  memcpy (bad, d, 40);
  bad[14] = 8;
  g_assert_null (lhrv_clip_texture_from_dib (bad, 40));
  g_bytes_unref (dib);

  /* PNG round trip through GDK, what image/png carries */
  GBytes *png = gdk_texture_save_to_png_bytes (t);
  back = gdk_texture_new_from_bytes (png, NULL);
  assert_same_pixels (t, back);
  g_object_unref (back);
  g_bytes_unref (png);
  g_object_unref (t);
}

/* The file list we put on the clipboard serializes with what the host announced (gnome-remote-desktop: stream file
 * clipboard, no file paths, huge files), and cannot without the host's file-stream support. */
static void
test_file_list (void)
{
  FILEDESCRIPTORW fd = { 0 };
  fd.dwFlags = FD_ATTRIBUTES | FD_FILESIZE;
  fd.nFileSizeLow = 150000;
  fd.cFileName[0] = 'a';
  BYTE *out = NULL;
  UINT32 len = 0;
  guint32 grd = CB_USE_LONG_FORMAT_NAMES | CB_STREAM_FILECLIP_ENABLED | CB_FILECLIP_NO_FILE_PATHS |
                CB_HUGE_FILE_SUPPORT_ENABLED;
  g_assert_cmphex (lhrv_clip_file_list_flags (grd), ==, CB_STREAM_FILECLIP_ENABLED | CB_HUGE_FILE_SUPPORT_ENABLED);
  g_assert_cmpuint (cliprdr_serialize_file_list_ex (lhrv_clip_file_list_flags (grd), &fd, 1, &out, &len), ==,
                    CHANNEL_RC_OK);
  g_assert_cmpuint (len, ==, 4 + sizeof (FILEDESCRIPTORW));
  free (out);
  out = NULL;
  g_assert_cmphex (lhrv_clip_file_list_flags (CB_STREAM_FILECLIP_ENABLED), ==, CB_STREAM_FILECLIP_ENABLED);
  g_assert_cmphex (lhrv_clip_file_list_flags (CB_USE_LONG_FORMAT_NAMES), ==, 0);
  g_assert_cmpuint (cliprdr_serialize_file_list_ex (lhrv_clip_file_list_flags (CB_USE_LONG_FORMAT_NAMES), &fd, 1,
                                                    &out, &len), !=, CHANNEL_RC_OK);
  free (out);
}

/* PNG goes out as "PNG" (Windows) and as "image/png" (the only PNG name gnome-remote-desktop maps) */
static void
test_names (void)
{
  g_assert_cmpstr (lhrv_clip_format_name (LHRV_CF_PNG), ==, "PNG");
  g_assert_cmpstr (lhrv_clip_format_name (LHRV_CF_PNG_MIME), ==, "image/png");
  g_assert_cmpstr (lhrv_clip_format_name (LHRV_CF_HTML), ==, "HTML Format");
  g_assert_cmpstr (lhrv_clip_format_name (LHRV_CF_FILES), ==, "FileGroupDescriptorW");
  g_assert_null (lhrv_clip_format_name (LHRV_CF_UNICODETEXT));
  g_assert_null (lhrv_clip_format_name (LHRV_CF_DIB));
}

int
main (int argc, char **argv)
{
  g_test_init (&argc, &argv, NULL);
  g_test_add_func ("/clipfmt/text", test_text);
  g_test_add_func ("/clipfmt/html", test_html);
  g_test_add_func ("/clipfmt/dib", test_dib);
  g_test_add_func ("/clipfmt/file-list", test_file_list);
  g_test_add_func ("/clipfmt/names", test_names);
  return g_test_run ();
}
