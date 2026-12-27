/* SPDX-License-Identifier: Apache-2.0 */
#include "luma-files-private.h"

#include <libintl.h>
#include <locale.h>
#include <string.h>

#define FILER_DOMAIN "nautilus"

/* Written to within this long: a download is running, not abandoned. */
#define DOWNLOAD_ALIVE_USEC (60 * G_USEC_PER_SEC)

static void
use_filer_words (void)
{
  static gsize done;

  if (g_once_init_enter (&done))
    {
      bind_textdomain_codeset (FILER_DOMAIN, "UTF-8");
      g_once_init_leave (&done, 1);
    }
}

const char *
_luma_files_gettext (const char *message)
{
  use_filer_words ();
  return dgettext (FILER_DOMAIN, message);
}

const char *
_luma_files_ngettext (const char *one, const char *many, gulong n)
{
  use_filer_words ();
  return dngettext (FILER_DOMAIN, one, many, n);
}

static const char *
extension (const char *name)
{
  const char *dot = name != NULL ? strrchr (name, '.') : NULL;

  return dot != NULL && dot != name && dot[1] != '\0' ? dot + 1 : NULL;
}

/* The endings browsers give a file they are still writing. */
static gsize
download_suffix (const char *name)
{
  static const char *const suffixes[] = { ".crdownload", ".opdownload", ".download", ".part", ".partial" };

  for (guint i = 0; name != NULL && i < G_N_ELEMENTS (suffixes); i++)
    if (g_str_has_suffix (name, suffixes[i]) && strlen (name) > strlen (suffixes[i]))
      return strlen (suffixes[i]);
  return 0;
}

/**
 * luma_files_shown_name:
 * @name: a file's display name
 *
 * What a tile says under the drawing: the name, and for a file that is still
 * being downloaded the name it will have.
 *
 * Returns: (transfer full): the name to show
 */
char *
luma_files_shown_name (const char *name)
{
  g_return_val_if_fail (name != NULL, NULL);
  return g_strndup (name, strlen (name) - download_suffix (name));
}

/**
 * luma_files_state:
 * @name: a file's display name
 * @modified_usec: when it was last written, in microseconds since 1970
 * @now_usec: the time now, or 0 to ask the clock
 *
 * Returns: whether a browser is still writing the file
 */
LumaFilesState
luma_files_state (const char *name, gint64 modified_usec, gint64 now_usec)
{
  if (download_suffix (name) == 0)
    return LUMA_FILES_STATE_COMPLETE;
  if (now_usec == 0)
    now_usec = g_get_real_time ();
  return now_usec - modified_usec < DOWNLOAD_ALIVE_USEC ? LUMA_FILES_STATE_DOWNLOADING : LUMA_FILES_STATE_UNFINISHED;
}

/**
 * luma_files_art:
 * @name: a file's display name
 * @content_type: (nullable): its content type
 * @icon: (nullable): the icon GIO gives it
 *
 * The drawing of a file that has no picture.
 *
 * Returns: (transfer full): an icon of the system's icon theme
 */
GIcon *
luma_files_art (const char *name, const char *content_type, GIcon *icon)
{
  const char *ending = extension (name);

  /* A voice memo is a note that was spoken; its app's mark goes on top. */
  if (ending != NULL && g_ascii_strcasecmp (ending, "ogg") == 0)
    return g_themed_icon_new ("text-x-generic");
  /* The browser's own type for a half-written file has no drawing. */
  if (download_suffix (name) != 0)
    {
      g_autofree char *whole = luma_files_shown_name (name);
      g_autofree char *guess = g_content_type_guess (whole, NULL, 0, NULL);

      return g_content_type_get_icon (guess);
    }
  if (icon != NULL)
    return g_object_ref (icon);
  return g_content_type_get_icon (content_type != NULL ? content_type : "application/octet-stream");
}

/**
 * luma_files_app_mark:
 * @name: a file's display name
 *
 * The app whose icon sits on the page of its own documents. Whoever draws the
 * tile leaves it out when a picture is shown, or when the icon isn't there.
 *
 * Returns: (nullable): an icon name
 */
const char *
luma_files_app_mark (const char *name)
{
  static const struct { const char *ending, *app; } marks[] = {
    { "md", "org.projectluma.Notes" }, { "pdf", "org.projectluma.Viewer" },
    { "ogg", "org.projectluma.VoiceMemos" }, { "stage", "io.luma.Stage" },
    { "grid", "io.luma.Grid" }, { "write", "io.luma.Write" },
  };
  const char *ending = extension (name);

  for (guint i = 0; ending != NULL && i < G_N_ELEMENTS (marks); i++)
    if (g_ascii_strcasecmp (ending, marks[i].ending) == 0)
      return marks[i].app;
  return NULL;
}

/**
 * luma_files_mark:
 * @content_type: (nullable): a content type
 *
 * Returns: the mark in the middle of the file's picture
 */
LumaFilesMark
luma_files_mark (const char *content_type)
{
  if (content_type != NULL && g_str_has_prefix (content_type, "video/"))
    return LUMA_FILES_MARK_PLAY;
  if (content_type != NULL && g_str_has_prefix (content_type, "audio/"))
    return LUMA_FILES_MARK_MUSIC;
  return LUMA_FILES_MARK_NONE;
}

/**
 * luma_files_picture_is_page:
 * @content_type: (nullable): a content type
 *
 * Returns: whether the file's picture is a sheet of paper, with a paper's corners
 */
gboolean
luma_files_picture_is_page (const char *content_type)
{
  return content_type != NULL &&
         !g_str_has_prefix (content_type, "image/") && !g_str_has_prefix (content_type, "video/") &&
         !g_str_has_prefix (content_type, "audio/") && !g_str_has_prefix (content_type, "font/");
}

/**
 * luma_files_format_size:
 * @size: bytes
 *
 * Returns: (transfer full): "2.1 MB", and "53 MB" rather than "53.0 MB"
 */
char *
luma_files_format_size (guint64 size)
{
  char *text = g_format_size (size);
  g_autofree char *zero = g_strconcat (localeconv ()->decimal_point, "0", NULL);
  char *at = strstr (text, zero);

  if (at != NULL && !g_ascii_isdigit (at[strlen (zero)]))
    memmove (at, at + strlen (zero), strlen (at + strlen (zero)) + 1);
  return text;
}

/**
 * luma_files_caption:
 * @is_folder: whether it is a folder
 * @size: the file's size in bytes, or -1
 * @n_items: how many things are in the folder, or -1 when nobody knows yet
 * @state: whether the file is still being downloaded
 *
 * The one line under the name. Empty rather than made up.
 *
 * Returns: (transfer full): the line
 */
char *
luma_files_caption (gboolean is_folder, gint64 size, int n_items, LumaFilesState state)
{
  g_autofree char *amount = NULL;

  if (is_folder)
    {
      if (n_items < 0)
        return g_strdup ("");
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wformat-nonliteral"
      return g_strdup_printf (_luma_files_ngettext ("%'u item", "%'u items", n_items), (guint) n_items);
    }
  if (size < 0)
    return g_strdup ("");
  amount = luma_files_format_size (size);
  if (state == LUMA_FILES_STATE_DOWNLOADING)
    return g_strdup_printf (_luma_files_gettext ("Downloading, %s"), amount);
  if (state == LUMA_FILES_STATE_UNFINISHED)
    return g_strdup_printf (_luma_files_gettext ("Not finished, %s"), amount);
#pragma GCC diagnostic pop
  return g_steal_pointer (&amount);
}

/**
 * luma_files_sort_groups_folders:
 * @sort: an order
 *
 * By date, what happened last comes first, whatever it is. In every other
 * order folders stand together, before the files.
 *
 * Returns: whether folders come first in this order
 */
gboolean
luma_files_sort_groups_folders (LumaFilesSort sort)
{
  return sort != LUMA_FILES_SORT_MODIFIED && sort != LUMA_FILES_SORT_MODIFIED_FIRST;
}

/* Filer's labels carry an access key: "Cu_t", or "剪切(_T)". A menu without
 * access keys shows the word alone. */
static char *
without_access_key (const char *label)
{
  GString *text = g_string_new (NULL);

  for (const char *p = label; *p != '\0'; p++)
    {
      if (p[0] == '(' && p[1] == '_' && p[2] != '\0' && p[3] == ')')
        {
          p += 3;
          continue;
        }
      if (*p == '_' && p[1] != '\0' && *++p != '_')
        {
          g_string_append_c (text, *p);
          continue;
        }
      g_string_append_c (text, *p);
    }
  return g_string_free (text, FALSE);
}

/**
 * luma_files_sort_label:
 * @sort: an order
 *
 * Returns: (transfer full): what Filer's menu calls the order
 */
char *
luma_files_sort_label (LumaFilesSort sort)
{
  static const struct { const char *context, *label; } labels[] = {
    [LUMA_FILES_SORT_MODIFIED] = { NULL, "Last _Modified" },
    [LUMA_FILES_SORT_MODIFIED_FIRST] = { NULL, "_First Modified" },
    [LUMA_FILES_SORT_NAME] = { "Sort Criterion", "_A-Z" },
    [LUMA_FILES_SORT_NAME_REVERSED] = { "Sort Criterion", "_Z-A" },
    [LUMA_FILES_SORT_SIZE] = { NULL, "_Size" },
    [LUMA_FILES_SORT_TYPE] = { NULL, "_Type" },
  };

  g_return_val_if_fail ((guint) sort < G_N_ELEMENTS (labels), NULL);
  use_filer_words ();
  return without_access_key (labels[sort].context != NULL
                             ? g_dpgettext2 (FILER_DOMAIN, labels[sort].context, labels[sort].label)
                             : _luma_files_gettext (labels[sort].label));
}

/**
 * luma_files_menu:
 * @n_selected: how many files the menu is for
 * @available: (array zero-terminated=1): what the caller can really do
 *
 * The menu of a selection, in Filer's words and Filer's order. An entry the
 * caller can't carry out is left out; so is one that is for a single file
 * when there are more.
 *
 * Returns: (transfer floating): groups of (id, label, accelerator), as aa(sss)
 */
GVariant *
luma_files_menu (guint n_selected, const char * const *available)
{
  static const struct { const char *id, *label, *key; gboolean single, group; } entries[] = {
    { "open", "_Open", "Return", FALSE, FALSE },
    { "open-with", "Open With", "", FALSE, FALSE },
    { "quick-look", "Quick Look", "space", TRUE, FALSE },
    { "cut", "Cu_t", "<Control>x", FALSE, TRUE },
    { "copy", "_Copy", "<Control>c", FALSE, FALSE },
    { "move-to", "Move to…", "", FALSE, FALSE },
    { "copy-to", "Copy to…", "", FALSE, FALSE },
    { "rename", "Rena_me…", "F2", TRUE, TRUE },
    { "compress", "C_ompress…", "", FALSE, FALSE },
    { "trash", "Mo_ve to Trash", "Delete", FALSE, FALSE },
    { "show", "Show in Filer", "", FALSE, TRUE },
    { "properties", "P_roperties", "<Alt>Return", FALSE, FALSE },
  };
  GVariantBuilder groups, group;
  gboolean any = FALSE;

  g_variant_builder_init (&groups, G_VARIANT_TYPE ("aa(sss)"));
  g_variant_builder_init (&group, G_VARIANT_TYPE ("a(sss)"));
  for (guint i = 0; i < G_N_ELEMENTS (entries); i++)
    {
      g_autofree char *label = NULL;

      if (entries[i].group && any)
        {
          g_variant_builder_add_value (&groups, g_variant_builder_end (&group));
          g_variant_builder_init (&group, G_VARIANT_TYPE ("a(sss)"));
          any = FALSE;
        }
      if (n_selected == 0 || (entries[i].single && n_selected > 1) || available == NULL ||
          !g_strv_contains (available, entries[i].id))
        continue;
      label = without_access_key (_luma_files_gettext (entries[i].label));
      g_variant_builder_add (&group, "(sss)", entries[i].id, label, entries[i].key);
      any = TRUE;
    }
  if (any)
    g_variant_builder_add_value (&groups, g_variant_builder_end (&group));
  else
    g_variant_builder_clear (&group);
  return g_variant_builder_end (&groups);
}
