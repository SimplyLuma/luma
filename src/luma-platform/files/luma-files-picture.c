/* SPDX-License-Identifier: Apache-2.0 */
#define _GNU_SOURCE
#include "luma-files-private.h"

#include <errno.h>
#include <fcntl.h>
#include <string.h>
#include <unistd.h>

/* The session's one cache of file pictures (the freedesktop.org thumbnail
 * specification), and the service that fills it. Nothing here decodes a file:
 * a cache entry is recognised by the first bytes of its PNG. */

#define SERVICE "org.projectluma.Thumbnails1"
#define SERVICE_PATH "/org/projectluma/Thumbnails1"
/* What may be on its way at once. The rest waits here, newest first, where
 * a file that scrolled away costs nothing to drop. */
#define AT_ONCE 6

G_DEFINE_BOXED_TYPE (LumaFilesPicture, luma_files_picture, luma_files_picture_copy, luma_files_picture_free)

LumaFilesPicture *
luma_files_picture_copy (const LumaFilesPicture *picture)
{
  LumaFilesPicture *copy = g_memdup2 (picture, sizeof *picture);
  copy->path = g_strdup (picture->path);
  return copy;
}

void
luma_files_picture_free (LumaFilesPicture *picture)
{
  g_free (picture->path);
  g_free (picture);
}

/* ── Filer's own settings ────────────────────────────────────────────────── */

static GSettings *
preferences (void)
{
  static GSettings *settings;
  static gsize done;

  if (g_once_init_enter (&done))
    {
      GSettingsSchemaSource *source = g_settings_schema_source_get_default ();
      g_autoptr (GSettingsSchema) schema =
        source != NULL ? g_settings_schema_source_lookup (source, "org.gnome.nautilus.preferences", TRUE) : NULL;

      if (schema != NULL)
        settings = g_settings_new_full (schema, NULL, NULL);
      g_once_init_leave (&done, 1);
    }
  return settings;
}

/**
 * luma_files_picture_allowed:
 * @file: a file
 * @content_type: (nullable): its content type
 * @size: its size in bytes
 *
 * Filer's preferences: whether to show pictures of files at all, only of
 * files on this computer, and up to which size (in megabytes) an image is
 * worth opening.
 *
 * Returns: whether the file may have a picture
 */
gboolean
luma_files_picture_allowed (GFile *file, const char *content_type, guint64 size)
{
  GSettings *settings = preferences ();
  g_autofree char *show = NULL;
  guint64 limit;

  if (content_type == NULL || g_str_has_prefix (content_type, "inode/"))
    return FALSE;
  if (settings == NULL)
    return g_file_is_native (file);
  show = g_settings_get_string (settings, "show-image-thumbnails");
  if (g_str_equal (show, "never") || (!g_str_equal (show, "always") && !g_file_is_native (file)))
    return FALSE;
  limit = g_settings_get_uint64 (settings, "thumbnail-limit");
  return !g_str_has_prefix (content_type, "image/") || size <= limit * 1000 * 1000;
}

/* ── The cache ───────────────────────────────────────────────────────────── */

static guint32
be32 (const guint8 *p)
{
  return (guint32) p[0] << 24 | (guint32) p[1] << 16 | (guint32) p[2] << 8 | p[3];
}

/* A cache entry counts when it says it was made from the file as it is now.
 * The size and the note are in front of the pixels. */
static gboolean
read_entry (const char *path, gint64 modified, LumaFilesPicture *found)
{
  static const guint8 magic[8] = { 0x89, 'P', 'N', 'G', '\r', '\n', 0x1a, '\n' };
  guint8 buffer[16384];
  gssize length = 0, got;
  gboolean current = FALSE;
  int fd = open (path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW);

  if (fd < 0)
    return FALSE;
  while (length < (gssize) sizeof buffer && (got = read (fd, buffer + length, sizeof buffer - length)) != 0)
    {
      if (got < 0 && errno == EINTR)
        continue;
      if (got < 0)
        break;
      length += got;
    }
  close (fd);
  if (length < 33 || memcmp (buffer, magic, 8) != 0 || memcmp (buffer + 12, "IHDR", 4) != 0)
    return FALSE;
  found->width = be32 (buffer + 16);
  found->height = be32 (buffer + 20);
  found->has_alpha = buffer[25] == 4 || buffer[25] == 6;

  for (gssize at = 8; at + 12 <= length;)
    {
      guint32 size = be32 (buffer + at);
      const char *type = (const char *) buffer + at + 4, *text = type + 4;

      if (memcmp (type, "IDAT", 4) == 0 || size > (guint32) (length - at - 12))
        break;
      if (memcmp (type, "tEXt", 4) == 0 && size > 13 && memcmp (text, "Thumb::MTime", 13) == 0)
        {
          g_autofree char *value = g_strndup (text + 13, size - 13);
          current = g_ascii_strtoll (value, NULL, 10) == modified;
          break;
        }
      at += 12 + (gssize) size;
    }
  return current && found->width > 0 && found->height > 0 && found->width <= 4096 && found->height <= 4096;
}

static const struct { const char *name; int pixels; } flavors[] = {
  { "normal", 128 }, { "large", 256 }, { "x-large", 512 }, { "xx-large", 1024 },
};

typedef struct
{
  char *uri;
  char *content_type;
  gint64 modified;
  int pixels;
} Wish;

static void
wish_free (Wish *wish)
{
  g_free (wish->uri);
  g_free (wish->content_type);
  g_free (wish);
}

static char *
entry_name (const char *uri)
{
  g_autofree char *sum = g_compute_checksum_for_string (G_CHECKSUM_MD5, uri, -1);
  return g_strconcat (sum, ".png", NULL);
}

static LumaFilesPicture *
look_up (Wish *wish, gboolean *failed)
{
  g_autofree char *name = entry_name (wish->uri);
  g_autofree char *miss = NULL;
  LumaFilesPicture found = { 0 };

  for (guint i = 0; i < G_N_ELEMENTS (flavors); i++)
    {
      g_autofree char *path = NULL;

      if (flavors[i].pixels < wish->pixels && i + 1 < G_N_ELEMENTS (flavors))
        continue;
      path = g_build_filename (g_get_user_cache_dir (), "thumbnails", flavors[i].name, name, NULL);
      if (read_entry (path, wish->modified, &found))
        {
          found.path = path;
          return luma_files_picture_copy (&found);
        }
    }
  /* gnome-desktop's note that this file, as it is now, has no picture. */
  miss = g_build_filename (g_get_user_cache_dir (), "thumbnails", "fail", "gnome-thumbnail-factory", name, NULL);
  *failed = read_entry (miss, wish->modified, &found);
  return NULL;
}

/* ── Asking the service ──────────────────────────────────────────────────── */

static GQueue waiting = G_QUEUE_INIT; /* GTask; main loop only */
static guint on_the_way;

static void ask_next (void);

/* Kinds of files nothing on this computer makes pictures of. Asked again now
 * and then: an application that can may have been installed. */
#define NO_PICTURES_USEC (5 * 60 * G_USEC_PER_SEC)
static GHashTable *no_pictures; /* content type -> gint64, when it was said; main loop only */

static gboolean
kind_has_no_pictures (const char *content_type)
{
  gint64 *said = no_pictures != NULL ? g_hash_table_lookup (no_pictures, content_type) : NULL;

  return said != NULL && g_get_monotonic_time () - *said < NO_PICTURES_USEC;
}

static void
note_no_pictures (const char *content_type)
{
  gint64 now = g_get_monotonic_time ();

  if (no_pictures == NULL)
    no_pictures = g_hash_table_new_full (g_str_hash, g_str_equal, g_free, g_free);
  g_hash_table_replace (no_pictures, g_strdup (content_type), g_memdup2 (&now, sizeof now));
}

static void
looked_again (GObject *source, GAsyncResult *result, gpointer user_data)
{
  g_autoptr (GTask) task = user_data;
  g_autoptr (GError) error = NULL;
  LumaFilesPicture *picture = g_task_propagate_pointer (G_TASK (result), &error);

  if (picture != NULL)
    g_task_return_pointer (task, picture, (GDestroyNotify) luma_files_picture_free);
  else if (error != NULL)
    g_task_return_error (task, g_steal_pointer (&error));
}

static void
look_up_thread (GTask *task, gpointer source, gpointer data, GCancellable *cancellable)
{
  gboolean failed = FALSE;
  LumaFilesPicture *picture = look_up (data, &failed);

  if (picture != NULL)
    g_task_return_pointer (task, picture, (GDestroyNotify) luma_files_picture_free);
  else if (failed)
    g_task_return_new_error (task, G_IO_ERROR, G_IO_ERROR_FAILED, "This file has no picture");
  else
    g_task_return_new_error (task, G_IO_ERROR, G_IO_ERROR_NOT_FOUND, "Nobody has made a picture of this file yet");
}

static void
answered (GObject *source, GAsyncResult *result, gpointer user_data)
{
  g_autoptr (GTask) task = user_data;
  g_autoptr (GError) error = NULL;
  g_autoptr (GVariant) answer = g_dbus_connection_call_finish (G_DBUS_CONNECTION (source), result, &error);
  g_autoptr (GTask) again = NULL;

  on_the_way--;
  ask_next ();
  if (g_task_return_error_if_cancelled (task))
    return;
  if (answer == NULL)
    {
      g_autofree char *name = g_dbus_error_get_remote_error (error);
      GIOErrorEnum code = G_IO_ERROR_FAILED;

      if (g_strcmp0 (name, SERVICE ".Error.Busy") == 0)
        code = G_IO_ERROR_BUSY;
      else if (g_strcmp0 (name, SERVICE ".Error.NotSupported") == 0)
        {
          code = G_IO_ERROR_NOT_SUPPORTED;
          note_no_pictures (((Wish *) g_task_get_task_data (task))->content_type);
        }
      g_dbus_error_strip_remote_error (error);
      g_task_return_new_error (task, G_IO_ERROR, code, "%s", error->message);
      return;
    }
  again = g_task_new (NULL, g_task_get_cancellable (task), looked_again, g_object_ref (task));
  g_task_set_task_data (again, g_task_get_task_data (task), NULL);
  g_object_set_data_full (G_OBJECT (again), "task", g_object_ref (task), g_object_unref);
  g_task_run_in_thread (again, look_up_thread);
}

static void
ask_next (void)
{
  while (on_the_way < AT_ONCE && !g_queue_is_empty (&waiting))
    {
      g_autoptr (GTask) task = g_queue_pop_head (&waiting);
      g_autoptr (GDBusConnection) session = NULL;
      Wish *wish = g_task_get_task_data (task);

      if (g_task_return_error_if_cancelled (task))
        continue;
      /* Every process that shows files is on the session bus already. */
      session = g_bus_get_sync (G_BUS_TYPE_SESSION, NULL, NULL);
      if (session == NULL)
        {
          g_task_return_new_error (task, G_IO_ERROR, G_IO_ERROR_NOT_CONNECTED, "No session bus");
          continue;
        }
      on_the_way++;
      /* No limit here: the service has its own, for each file. */
      g_dbus_connection_call (session, SERVICE, SERVICE_PATH, SERVICE, "Create",
                              g_variant_new ("(ssxu)", wish->uri, wish->content_type, wish->modified,
                                             (guint32) wish->pixels),
                              NULL, G_DBUS_CALL_FLAGS_NONE, G_MAXINT, NULL, answered, g_steal_pointer (&task));
    }
}

static void
looked_up (GObject *source, GAsyncResult *result, gpointer user_data)
{
  g_autoptr (GTask) task = user_data;
  g_autoptr (GError) error = NULL;
  LumaFilesPicture *picture = g_task_propagate_pointer (G_TASK (result), &error);

  if (picture != NULL)
    g_task_return_pointer (task, picture, (GDestroyNotify) luma_files_picture_free);
  else if (kind_has_no_pictures (((Wish *) g_task_get_task_data (task))->content_type))
    g_task_return_new_error (task, G_IO_ERROR, G_IO_ERROR_NOT_SUPPORTED, "Nothing makes pictures of this kind of file");
  else if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_NOT_FOUND))
    {
      g_queue_push_head (&waiting, g_steal_pointer (&task));
      ask_next ();
    }
  else
    g_task_return_error (task, g_steal_pointer (&error));
}

/**
 * luma_files_picture_request_async:
 * @uri: a file's address
 * @content_type: its content type
 * @modified: when it was last written, in seconds since 1970
 * @pixels: the longest side it will be drawn at
 * @cancellable: (nullable): cancel it when nobody can see the file any more
 * @callback: (scope async): called when the picture is there, or can't be
 * @user_data: for @callback
 *
 * The file's picture from the session's cache, made first when there is none.
 * %G_IO_ERROR_BUSY says that the file is being written: ask again later.
 */
void
luma_files_picture_request_async (const char *uri, const char *content_type, gint64 modified, int pixels,
                                  GCancellable *cancellable, GAsyncReadyCallback callback, gpointer user_data)
{
  GTask *task = g_task_new (NULL, cancellable, callback, user_data);
  g_autoptr (GTask) lookup = NULL;
  Wish *wish = g_new0 (Wish, 1);

  g_task_set_source_tag (task, luma_files_picture_request_async);
  wish->uri = g_strdup (uri);
  wish->content_type = g_strdup (content_type != NULL ? content_type : "application/octet-stream");
  wish->modified = modified;
  wish->pixels = pixels;
  g_task_set_task_data (task, wish, (GDestroyNotify) wish_free);

  lookup = g_task_new (NULL, cancellable, looked_up, g_object_ref (task));
  g_task_set_task_data (lookup, wish, NULL);
  g_object_set_data_full (G_OBJECT (lookup), "task", task, g_object_unref);
  g_task_run_in_thread (lookup, look_up_thread);
}

/**
 * luma_files_picture_request_finish:
 * @result: what the callback got
 * @error: why there is no picture
 *
 * Returns: (transfer full): the picture, or %NULL
 */
LumaFilesPicture *
luma_files_picture_request_finish (GAsyncResult *result, GError **error)
{
  return g_task_propagate_pointer (G_TASK (result), error);
}
