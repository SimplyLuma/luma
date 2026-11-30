/* SPDX-License-Identifier: Apache-2.0 */
#include "lhrv-clipfmt.h"

#include <string.h>
#include <freerdp/channels/cliprdr.h>

const char *
lhrv_clip_format_name (guint32 id)
{
  switch (id)
    {
    case LHRV_CF_HTML: return LHRV_NAME_HTML;
    case LHRV_CF_PNG: return LHRV_NAME_PNG;
    case LHRV_CF_PNG_MIME: return LHRV_NAME_PNG_MIME;
    case LHRV_CF_FILES: return LHRV_NAME_FILES;
    default: return NULL;
    }
}

guint32
lhrv_clip_file_list_flags (guint32 server_general_flags)
{
  return server_general_flags & (CB_STREAM_FILECLIP_ENABLED | CB_HUGE_FILE_SUPPORT_ENABLED);
}

GBytes *
lhrv_clip_utf16_from_utf8 (const char *text, gssize len)
{
  if (len < 0)
    len = strlen (text);
  GString *crlf = g_string_sized_new (len + 16);
  for (gssize i = 0; i < len; i++)
    {
      if (text[i] == '\n' && (i == 0 || text[i - 1] != '\r'))
        g_string_append_c (crlf, '\r');
      g_string_append_c (crlf, text[i]);
    }
  glong n = 0;
  gunichar2 *u = g_utf8_to_utf16 (crlf->str, crlf->len, NULL, &n, NULL);
  g_string_free (crlf, TRUE);
  if (!u)
    return NULL;
  /* g_utf8_to_utf16 already NUL-terminates; carry the terminator, as CF_UNICODETEXT expects. */
  gsize bytes = (n + 1) * sizeof (gunichar2);
  guint8 *le = g_malloc (bytes);
  for (glong i = 0; i <= n; i++)
    {
      le[2 * i] = u[i] & 0xFF;
      le[2 * i + 1] = u[i] >> 8;
    }
  g_free (u);
  return g_bytes_new_take (le, bytes);
}

char *
lhrv_clip_utf8_from_utf16 (const guint8 *data, gsize size)
{
  gsize units = size / 2, n = 0;
  gunichar2 *u = g_new (gunichar2, units + 1);
  for (; n < units; n++)
    {
      u[n] = data[2 * n] | (data[2 * n + 1] << 8);
      if (u[n] == 0)
        break;
    }
  char *utf8 = g_utf16_to_utf8 (u, n, NULL, NULL, NULL);
  g_free (u);
  if (!utf8)
    return NULL;
  /* CRLF -> LF in place */
  char *w = utf8;
  for (char *r = utf8; *r; r++)
    if (!(r[0] == '\r' && r[1] == '\n'))
      *w++ = *r;
  *w = '\0';
  return utf8;
}

#define CFHTML_HEADER "Version:0.9\r\nStartHTML:%010u\r\nEndHTML:%010u\r\nStartFragment:%010u\r\nEndFragment:%010u\r\n"

GBytes *
lhrv_clip_cfhtml_from_html (const char *html, gsize len)
{
  const char *pre = "<html><body>\r\n<!--StartFragment-->", *post = "<!--EndFragment-->\r\n</body></html>";
  gboolean whole = g_strstr_len (html, len, "<html") || g_strstr_len (html, len, "<HTML");
  guint header = strlen (CFHTML_HEADER) + 4 * (10 - 5); /* each 5-char %010u prints 10 digits */
  guint start_html = header;
  guint start_frag = whole ? start_html : start_html + strlen (pre);
  guint end_frag = start_frag + len;
  guint end_html = whole ? end_frag : end_frag + strlen (post);
  GString *s = g_string_new (NULL);

  g_string_printf (s, CFHTML_HEADER, start_html, end_html, start_frag, end_frag);
  g_assert (s->len == header);
  if (!whole)
    g_string_append (s, pre);
  g_string_append_len (s, html, len);
  if (!whole)
    g_string_append (s, post);
  g_string_append_c (s, '\0'); /* CF_HTML is NUL-terminated */
  gsize n = s->len;
  return g_bytes_new_take (g_string_free (s, FALSE), n);
}

static gboolean
header_value (const char *hdr, gsize hdr_len, const char *key, gint64 *out)
{
  const char *p = g_strstr_len (hdr, hdr_len, key);
  if (!p)
    return FALSE;
  p += strlen (key);
  char *end = NULL;
  gint64 v = g_ascii_strtoll (p, &end, 10);
  if (end == p)
    return FALSE;
  *out = v;
  return TRUE;
}

char *
lhrv_clip_html_from_cfhtml (const guint8 *data, gsize size)
{
  const char *s = (const char *) data;
  gsize len = strnlen (s, size);
  /* The header ends where the markup starts. */
  const char *lt = memchr (s, '<', len);
  gsize hdr_len = lt ? (gsize) (lt - s) : len;
  gint64 a = -1, b = -1;

  if (!g_strstr_len (s, hdr_len, "Version:"))
    return g_strndup (s, len);
  if (!(header_value (s, hdr_len, "StartHTML:", &a) && header_value (s, hdr_len, "EndHTML:", &b) && a >= 0 && b > a &&
        (gsize) b <= len))
    {
      if (!(header_value (s, hdr_len, "StartFragment:", &a) && header_value (s, hdr_len, "EndFragment:", &b) &&
            a >= 0 && b > a && (gsize) b <= len))
        return lt ? g_strndup (lt, len - hdr_len) : NULL;
    }
  return g_strndup (s + a, b - a);
}

static void
put32 (guint8 *p, guint32 v)
{
  p[0] = v;
  p[1] = v >> 8;
  p[2] = v >> 16;
  p[3] = v >> 24;
}

static guint32
get32 (const guint8 *p)
{
  return p[0] | (p[1] << 8) | (p[2] << 16) | ((guint32) p[3] << 24);
}

GBytes *
lhrv_clip_dib_from_texture (GdkTexture *texture)
{
  int w = gdk_texture_get_width (texture), h = gdk_texture_get_height (texture);
  gsize stride = (gsize) w * 4;
  gsize size = 40 + stride * h;
  guint8 *dib = g_malloc0 (size);
  guint8 *pixels = g_malloc (stride * h);
  GdkTextureDownloader *dl = gdk_texture_downloader_new (texture);

  gdk_texture_downloader_set_format (dl, GDK_MEMORY_B8G8R8A8);
  gdk_texture_downloader_download_into (dl, pixels, stride);
  gdk_texture_downloader_free (dl);

  put32 (dib + 0, 40);
  put32 (dib + 4, w);
  put32 (dib + 8, h); /* positive: bottom-up */
  dib[12] = 1;        /* planes */
  dib[14] = 32;       /* bpp */
  put32 (dib + 16, 0); /* BI_RGB */
  put32 (dib + 20, stride * h);
  put32 (dib + 24, 2835); /* 72 dpi */
  put32 (dib + 28, 2835);
  for (int y = 0; y < h; y++)
    memcpy (dib + 40 + stride * (h - 1 - y), pixels + stride * y, stride);
  g_free (pixels);
  return g_bytes_new_take (dib, size);
}

static int
mask_shift (guint32 m)
{
  int s = 0;
  if (!m)
    return -1;
  while (!(m & 1))
    {
      m >>= 1;
      s++;
    }
  return s;
}

GdkTexture *
lhrv_clip_texture_from_dib (const guint8 *data, gsize size)
{
  if (size < 40)
    return NULL;
  guint32 hdr = get32 (data);
  gint32 w = (gint32) get32 (data + 4), hh = (gint32) get32 (data + 8);
  guint bpp = data[14] | (data[15] << 8);
  guint32 comp = get32 (data + 16);
  guint32 clr_used = get32 (data + 32);
  guint32 rm = 0x00FF0000, gm = 0x0000FF00, bm = 0x000000FF, am = 0;
  gsize off = hdr;

  if (hdr < 40 || hdr > size || w <= 0 || hh == 0 || w > 32768 || ABS (hh) > 32768)
    return NULL;
  if (bpp != 24 && bpp != 32)
    return NULL;
  if (comp == 3 /* BI_BITFIELDS */ || comp == 6 /* BI_ALPHABITFIELDS */)
    {
      if (hdr >= 52)
        {
          rm = get32 (data + 40);
          gm = get32 (data + 44);
          bm = get32 (data + 48);
          if (hdr >= 56)
            am = get32 (data + 52);
        }
      else
        {
          if (size < 40 + 12)
            return NULL;
          rm = get32 (data + 40);
          gm = get32 (data + 44);
          bm = get32 (data + 48);
          off = 52;
          if (comp == 6)
            {
              if (size < 56)
                return NULL;
              am = get32 (data + 52);
              off = 56;
            }
        }
    }
  else if (comp != 0)
    return NULL;
  else if (hdr >= 56 && bpp == 32)
    am = 0; /* BI_RGB: the fourth byte is reserved */
  off += (gsize) clr_used * 4;

  int h = ABS (hh);
  gsize src_stride = (((gsize) w * bpp + 31) / 32) * 4;
  if (off > size || src_stride * h > size - off)
    return NULL;

  int rs = mask_shift (rm), gs = mask_shift (gm), bs = mask_shift (bm), as = mask_shift (am);
  if (rs < 0 || gs < 0 || bs < 0)
    return NULL;
  gsize stride = (gsize) w * 4;
  guint8 *out = g_malloc (stride * h);
  for (int y = 0; y < h; y++)
    {
      const guint8 *src = data + off + src_stride * (hh > 0 ? h - 1 - y : y);
      guint8 *dst = out + stride * y;
      for (int x = 0; x < w; x++)
        {
          guint32 px = bpp == 32 ? get32 (src + 4 * x) : (guint32) (src[3 * x] | (src[3 * x + 1] << 8) |
                                                                     (src[3 * x + 2] << 16));
          dst[4 * x + 0] = (px & bm) >> bs;
          dst[4 * x + 1] = (px & gm) >> gs;
          dst[4 * x + 2] = (px & rm) >> rs;
          dst[4 * x + 3] = as >= 0 ? (px & am) >> as : 0xFF;
        }
    }
  GBytes *bytes = g_bytes_new_take (out, stride * h);
  GdkTexture *t = gdk_memory_texture_new (w, h, GDK_MEMORY_B8G8R8A8, bytes, stride);
  g_bytes_unref (bytes);
  return t;
}
