/* SPDX-License-Identifier: Apache-2.0 */
/* Clipboard data conversion between GTK (UTF-8 text, text/html, image/png) and Windows clipboard formats as cliprdr
 * carries them (CF_UNICODETEXT, "HTML Format", "PNG", CF_DIB). Pure functions, unit-tested. */
#pragma once

#include <gdk/gdk.h>

G_BEGIN_DECLS

#define LHRV_CF_TEXT        1u
#define LHRV_CF_DIB         8u
#define LHRV_CF_UNICODETEXT 13u
#define LHRV_CF_DIBV5       17u

/* Our own ids for registered formats in the lists we send. */
#define LHRV_CF_HTML        0xD010u
#define LHRV_CF_PNG         0xD011u
#define LHRV_CF_FILES       0xD012u
#define LHRV_CF_PNG_MIME    0xD013u

#define LHRV_NAME_HTML  "HTML Format"
#define LHRV_NAME_PNG   "PNG"
/* the same PNG under the name gnome-remote-desktop maps to image/png (it takes no "PNG") */
#define LHRV_NAME_PNG_MIME "image/png"
#define LHRV_NAME_FILES "FileGroupDescriptorW"

/* UTF-8 (LF) -> UTF-16LE (CRLF), NUL-terminated. */
GBytes *lhrv_clip_utf16_from_utf8(const char *text, gssize len);
/* UTF-16LE (CRLF, up to the first NUL) -> UTF-8 (LF). NULL on invalid UTF-16. */
char *lhrv_clip_utf8_from_utf16(const guint8 *data, gsize size);

/* HTML -> CF_HTML ("HTML Format": Version/StartHTML/EndHTML/StartFragment/EndFragment header). */
GBytes *lhrv_clip_cfhtml_from_html(const char *html, gsize len);
/* CF_HTML -> HTML (the StartHTML..EndHTML document, else the fragment; data without a header passes through). */
char *lhrv_clip_html_from_cfhtml(const guint8 *data, gsize size);

/* The name a format id of ours goes by in the lists we send (NULL for predefined formats). */
const char *lhrv_clip_format_name(guint32 id);

/* The flags for cliprdr_serialize_file_list_ex(): the file-stream features both sides announced in their general
 * capability sets (we announce CB_STREAM_FILECLIP_ENABLED and CB_HUGE_FILE_SUPPORT_ENABLED). Without
 * CB_STREAM_FILECLIP_ENABLED from the host no file list can be sent. */
guint32 lhrv_clip_file_list_flags(guint32 server_general_flags);

/* Texture -> CF_DIB (BITMAPINFOHEADER, 32 bpp BI_RGB, bottom-up). */
GBytes *lhrv_clip_dib_from_texture(GdkTexture *texture);
/* CF_DIB / CF_DIBV5 (24/32 bpp, BI_RGB or BI_BITFIELDS, either row order) -> texture. NULL when unsupported. */
GdkTexture *lhrv_clip_texture_from_dib(const guint8 *data, gsize size);

G_END_DECLS
