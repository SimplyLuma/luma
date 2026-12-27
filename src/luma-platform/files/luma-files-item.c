/* SPDX-License-Identifier: Apache-2.0 */
#include "luma-files-private.h"

#include <string.h>

/* One file as people see it. An item keeps its identity while its file
 * changes: whoever shows it listens to ::changed and updates what it drew. */
struct _LumaFilesItem
{
  GObject parent_instance;

  GFile *file;
  char *uri;
  char *name;
  char *shown_name;
  char *key;
  char *content_type;
  char *type_name;
  GIcon *icon;
  gboolean is_folder;
  gboolean sorts_last;
  gint64 size;
  gint64 modified;
  gint64 created;
  int n_items;
  gboolean counting;
  LumaFilesState state;

  LumaFilesPictureState picture_state;
  LumaFilesPicture *picture;
  GCancellable *picture_cancellable;
  int picture_pixels;
  guint retry_id;
};

enum { CHANGED, N_SIGNALS };
static guint signals[N_SIGNALS];

G_DEFINE_FINAL_TYPE (LumaFilesItem, luma_files_item, G_TYPE_OBJECT)

static void
luma_files_item_dispose (GObject *object)
{
  LumaFilesItem *self = LUMA_FILES_ITEM (object);

  g_cancellable_cancel (self->picture_cancellable);
  g_clear_object (&self->picture_cancellable);
  g_clear_handle_id (&self->retry_id, g_source_remove);
  G_OBJECT_CLASS (luma_files_item_parent_class)->dispose (object);
}

static void
luma_files_item_finalize (GObject *object)
{
  LumaFilesItem *self = LUMA_FILES_ITEM (object);

  g_clear_object (&self->file);
  g_clear_object (&self->icon);
  g_free (self->uri);
  g_free (self->name);
  g_free (self->shown_name);
  g_free (self->key);
  g_free (self->content_type);
  g_free (self->type_name);
  g_clear_pointer (&self->picture, luma_files_picture_free);
  G_OBJECT_CLASS (luma_files_item_parent_class)->finalize (object);
}

static void
luma_files_item_class_init (LumaFilesItemClass *klass)
{
  GObjectClass *object_class = G_OBJECT_CLASS (klass);

  object_class->dispose = luma_files_item_dispose;
  object_class->finalize = luma_files_item_finalize;
  /**
   * LumaFilesItem::changed:
   *
   * The file, its count or its picture is not what it was.
   */
  signals[CHANGED] = g_signal_new ("changed", G_TYPE_FROM_CLASS (klass), G_SIGNAL_RUN_LAST,
                                   0, NULL, NULL, NULL, G_TYPE_NONE, 0);
}

static void
luma_files_item_init (LumaFilesItem *self)
{
  self->n_items = -1;
}

static gint64
time_of (GFileInfo *info, const char *seconds, const char *usec)
{
  if (!g_file_info_has_attribute (info, seconds))
    return 0;
  return (gint64) g_file_info_get_attribute_uint64 (info, seconds) * G_USEC_PER_SEC +
         g_file_info_get_attribute_uint32 (info, usec);
}

/**
 * luma_files_item_new:
 * @file: where it is
 * @info: at least %LUMA_FILES_ATTRIBUTES of it
 *
 * Returns: (transfer full): the file as it is shown
 */
LumaFilesItem *
luma_files_item_new (GFile *file, GFileInfo *info)
{
  LumaFilesItem *self = g_object_new (LUMA_FILES_TYPE_ITEM, NULL);
  const char *custom = g_file_info_get_attribute_string (info, "metadata::custom-icon");
  const char *custom_name = g_file_info_get_attribute_string (info, "metadata::custom-icon-name");
  GIcon *standard = G_ICON (g_file_info_get_attribute_object (info, G_FILE_ATTRIBUTE_STANDARD_ICON));

  self->file = g_object_ref (file);
  self->uri = g_file_get_uri (file);
  self->name = g_strdup (g_file_info_get_attribute_string (info, G_FILE_ATTRIBUTE_STANDARD_DISPLAY_NAME));
  if (self->name == NULL)
    self->name = g_file_get_basename (file);
  self->shown_name = luma_files_shown_name (self->name);
  self->key = g_utf8_collate_key_for_filename (self->name, -1);
  self->sorts_last = self->name[0] == '.' || self->name[0] == '#';
  self->content_type = g_strdup (g_file_info_get_attribute_string (info, G_FILE_ATTRIBUTE_STANDARD_CONTENT_TYPE));
  self->is_folder = g_file_info_get_attribute_uint32 (info, G_FILE_ATTRIBUTE_STANDARD_TYPE) == G_FILE_TYPE_DIRECTORY;
  self->size = !self->is_folder && g_file_info_has_attribute (info, G_FILE_ATTRIBUTE_STANDARD_SIZE)
               ? (gint64) g_file_info_get_attribute_uint64 (info, G_FILE_ATTRIBUTE_STANDARD_SIZE) : -1;
  self->modified = time_of (info, G_FILE_ATTRIBUTE_TIME_MODIFIED, G_FILE_ATTRIBUTE_TIME_MODIFIED_USEC);
  self->created = time_of (info, G_FILE_ATTRIBUTE_TIME_CREATED, G_FILE_ATTRIBUTE_TIME_CREATED_USEC);
  self->state = self->is_folder ? LUMA_FILES_STATE_COMPLETE : luma_files_state (self->name, self->modified, 0);

  if (custom != NULL)
    {
      g_autoptr (GFile) picture = strstr (custom, "://") != NULL
                                  ? g_file_new_for_uri (custom) : g_file_resolve_relative_path (file, custom);
      self->icon = g_file_icon_new (picture);
    }
  else if (custom_name != NULL)
    self->icon = g_themed_icon_new (custom_name);
  else if (self->is_folder)
    self->icon = standard != NULL ? g_object_ref (standard) : g_themed_icon_new ("folder");
  else
    self->icon = luma_files_art (self->name, self->content_type, standard);
  return self;
}

/* Take over what a newer look at the same file found. */
gboolean
_luma_files_item_absorb (LumaFilesItem *self, LumaFilesItem *fresh)
{
  gboolean written = self->modified != fresh->modified || self->size != fresh->size;

  if (!written && self->is_folder == fresh->is_folder && self->state == fresh->state &&
      g_strcmp0 (self->name, fresh->name) == 0 && g_strcmp0 (self->content_type, fresh->content_type) == 0 &&
      g_icon_equal (self->icon, fresh->icon))
    return FALSE;

#define TAKE(field) G_STMT_START { __typeof__ (self->field) old = self->field; self->field = fresh->field; fresh->field = old; } G_STMT_END
  TAKE (name);
  TAKE (shown_name);
  TAKE (key);
  TAKE (content_type);
  TAKE (type_name);
  TAKE (icon);
#undef TAKE
  self->sorts_last = fresh->sorts_last;
  self->is_folder = fresh->is_folder;
  self->size = fresh->size;
  self->modified = fresh->modified;
  self->created = fresh->created;
  self->state = fresh->state;
  if (written)
    {
      /* The old picture stays up until the new one is there. */
      g_cancellable_cancel (self->picture_cancellable);
      g_clear_object (&self->picture_cancellable);
      g_clear_handle_id (&self->retry_id, g_source_remove);
      self->picture_state = LUMA_FILES_PICTURE_NONE;
      if (self->is_folder && self->n_items >= 0)
        luma_files_item_count (self);
      if (self->picture_pixels > 0)
        luma_files_item_request_picture (self, self->picture_pixels);
    }
  g_signal_emit (self, signals[CHANGED], 0);
  return TRUE;
}

/* Time alone ends a download nobody writes any more. */
gboolean
_luma_files_item_state_passed (LumaFilesItem *self)
{
  LumaFilesState state = self->is_folder ? self->state : luma_files_state (self->name, self->modified, 0);

  if (state != self->state)
    {
      self->state = state;
      g_signal_emit (self, signals[CHANGED], 0);
    }
  return self->state == LUMA_FILES_STATE_DOWNLOADING;
}

const char *
_luma_files_item_key (LumaFilesItem *self)
{
  return self->key;
}

/**
 * luma_files_item_get_file:
 *
 * Returns: (transfer none): where it is
 */
GFile *luma_files_item_get_file (LumaFilesItem *self) { return self->file; }
const char *luma_files_item_get_uri (LumaFilesItem *self) { return self->uri; }
/**
 * luma_files_item_get_name:
 *
 * Returns: its whole name, the one to rename
 */
const char *luma_files_item_get_name (LumaFilesItem *self) { return self->name; }
/**
 * luma_files_item_get_shown_name:
 *
 * Returns: the name under the drawing
 */
const char *luma_files_item_get_shown_name (LumaFilesItem *self) { return self->shown_name; }
/**
 * luma_files_item_get_content_type:
 *
 * Returns: (nullable): its content type
 */
const char *luma_files_item_get_content_type (LumaFilesItem *self) { return self->content_type; }
/**
 * luma_files_item_get_icon:
 *
 * Returns: (transfer none): the drawing for when there is no picture
 */
GIcon *luma_files_item_get_icon (LumaFilesItem *self) { return self->icon; }
/**
 * luma_files_item_get_app_mark:
 *
 * Returns: (nullable): the app whose document it is, see luma_files_app_mark()
 */
const char *luma_files_item_get_app_mark (LumaFilesItem *self) { return self->is_folder ? NULL : luma_files_app_mark (self->shown_name); }
LumaFilesMark luma_files_item_get_mark (LumaFilesItem *self) { return self->is_folder ? LUMA_FILES_MARK_NONE : luma_files_mark (self->content_type); }
LumaFilesState luma_files_item_get_state (LumaFilesItem *self) { return self->state; }
gboolean luma_files_item_is_folder (LumaFilesItem *self) { return self->is_folder; }
/**
 * luma_files_item_get_size:
 *
 * Returns: bytes, or -1 for a folder and where nobody knows
 */
gint64 luma_files_item_get_size (LumaFilesItem *self) { return self->size; }
/**
 * luma_files_item_get_modified:
 *
 * Returns: microseconds since 1970, or 0
 */
gint64 luma_files_item_get_modified (LumaFilesItem *self) { return self->modified; }
/**
 * luma_files_item_get_created:
 *
 * Returns: microseconds since 1970, or 0 where the file system can't say
 */
gint64 luma_files_item_get_created (LumaFilesItem *self) { return self->created; }
/**
 * luma_files_item_get_n_items:
 *
 * Returns: what luma_files_item_count() found in the folder, or -1
 */
int luma_files_item_get_n_items (LumaFilesItem *self) { return self->n_items; }

/**
 * luma_files_item_dup_caption:
 *
 * Returns: (transfer full): the line under the name
 */
char *
luma_files_item_dup_caption (LumaFilesItem *self)
{
  return luma_files_caption (self->is_folder, self->size, self->n_items, self->state);
}

static const char *
type_name (LumaFilesItem *self)
{
  if (self->type_name == NULL)
    self->type_name = self->content_type != NULL ? g_content_type_get_description (self->content_type) : g_strdup ("");
  return self->type_name;
}

static int
by_name (LumaFilesItem *a, LumaFilesItem *b)
{
  int order;

  if (a->sorts_last != b->sorts_last)
    return a->sorts_last ? 1 : -1;
  order = strcmp (a->key, b->key);
  return order != 0 ? order : strcmp (a->uri, b->uri);
}

/**
 * luma_files_item_compare:
 * @a: a file
 * @b: another file
 * @sort: the order
 *
 * Returns: less than 0 when @a stands before @b, more than 0 when it stands after
 */
int
luma_files_item_compare (LumaFilesItem *a, LumaFilesItem *b, LumaFilesSort sort)
{
  if (a == b)
    return 0;
  if (a->is_folder != b->is_folder && luma_files_sort_groups_folders (sort))
    return a->is_folder ? -1 : 1;
  switch (sort)
    {
    case LUMA_FILES_SORT_MODIFIED:
      if (a->modified != b->modified)
        return a->modified > b->modified ? -1 : 1;
      break;
    case LUMA_FILES_SORT_MODIFIED_FIRST:
      if (a->modified != b->modified)
        return a->modified < b->modified ? -1 : 1;
      break;
    case LUMA_FILES_SORT_NAME_REVERSED:
      return -by_name (a, b);
    case LUMA_FILES_SORT_SIZE:
      if (a->size != b->size)
        return a->size > b->size ? -1 : 1;
      break;
    case LUMA_FILES_SORT_TYPE:
      if (!a->is_folder && g_strcmp0 (a->content_type, b->content_type) != 0)
        {
          int order = g_utf8_collate (type_name (a), type_name (b));
          if (order != 0)
            return order;
        }
      break;
    case LUMA_FILES_SORT_NAME:
    default:
      break;
    }
  return by_name (a, b);
}

/* ── How many things are in a folder ─────────────────────────────────────── */

static void
count_thread (GTask *task, gpointer source, gpointer data, GCancellable *cancellable)
{
  g_autoptr (GFileEnumerator) children =
    g_file_enumerate_children (G_FILE (data), "standard::is-hidden,standard::is-backup",
                               G_FILE_QUERY_INFO_NONE, NULL, NULL);
  int count = 0;

  while (children != NULL)
    {
      g_autoptr (GFileInfo) info = g_file_enumerator_next_file (children, NULL, NULL);
      if (info == NULL)
        break;
      if (!g_file_info_get_attribute_boolean (info, "standard::is-hidden") &&
          !g_file_info_get_attribute_boolean (info, "standard::is-backup"))
        count++;
    }
  g_task_return_int (task, children != NULL ? count : -1);
}

static void
counted (GObject *source, GAsyncResult *result, gpointer user_data)
{
  LumaFilesItem *self = LUMA_FILES_ITEM (source);
  int count = g_task_propagate_int (G_TASK (result), NULL);

  self->counting = FALSE;
  if (count != self->n_items)
    {
      self->n_items = count;
      g_signal_emit (self, signals[CHANGED], 0);
    }
}

/**
 * luma_files_item_count:
 *
 * Count what is in the folder, away from the main loop. Ask for the folders
 * that can be seen, not for all of them.
 */
void
luma_files_item_count (LumaFilesItem *self)
{
  g_autoptr (GTask) task = NULL;

  g_return_if_fail (LUMA_FILES_IS_ITEM (self));
  if (!self->is_folder || self->counting)
    return;
  self->counting = TRUE;
  task = g_task_new (self, NULL, counted, NULL);
  g_task_set_priority (task, G_PRIORITY_LOW);
  g_task_set_task_data (task, g_object_ref (self->file), g_object_unref);
  g_task_run_in_thread (task, count_thread);
}

/* ── Its picture ─────────────────────────────────────────────────────────── */

static gboolean
retry_picture (gpointer data)
{
  LumaFilesItem *self = data;

  self->retry_id = 0;
  self->picture_state = LUMA_FILES_PICTURE_NONE;
  luma_files_item_request_picture (self, self->picture_pixels);
  return G_SOURCE_REMOVE;
}

static void
picture_ready (GObject *source, GAsyncResult *result, gpointer user_data)
{
  g_autoptr (LumaFilesItem) self = user_data;
  g_autoptr (GError) error = NULL;
  LumaFilesPicture *picture = luma_files_picture_request_finish (result, &error);

  if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
    return;
  g_clear_object (&self->picture_cancellable);
  if (picture != NULL)
    {
      g_clear_pointer (&self->picture, luma_files_picture_free);
      self->picture = picture;
      self->picture_state = LUMA_FILES_PICTURE_READY;
    }
  else
    {
      self->picture_state = LUMA_FILES_PICTURE_FAILED;
      /* Still being written: look again when it has settled. */
      if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_BUSY) && self->retry_id == 0)
        self->retry_id = g_timeout_add_seconds (4, retry_picture, self);
      else
        g_clear_pointer (&self->picture, luma_files_picture_free);
    }
  g_signal_emit (self, signals[CHANGED], 0);
}

/**
 * luma_files_item_request_picture:
 * @pixels: the longest side it will be drawn at, in device pixels
 *
 * Ask for the file's picture. It comes with ::changed, from the cache or, the
 * first time, from the thumbnail service; the main loop waits for neither.
 */
void
luma_files_item_request_picture (LumaFilesItem *self, int pixels)
{
  g_return_if_fail (LUMA_FILES_IS_ITEM (self));

  if (self->picture_state == LUMA_FILES_PICTURE_READY &&
      MAX (self->picture->width, self->picture->height) >= pixels)
    return;
  if (self->picture_state != LUMA_FILES_PICTURE_NONE && pixels <= self->picture_pixels)
    return;
  self->picture_pixels = pixels;
  if (self->is_folder || self->state != LUMA_FILES_STATE_COMPLETE || G_IS_FILE_ICON (self->icon) ||
      !luma_files_picture_allowed (self->file, self->content_type, MAX (self->size, 0)))
    return;
  g_cancellable_cancel (self->picture_cancellable);
  g_clear_object (&self->picture_cancellable);
  g_clear_handle_id (&self->retry_id, g_source_remove);
  self->picture_cancellable = g_cancellable_new ();
  self->picture_state = LUMA_FILES_PICTURE_WAITING;
  luma_files_picture_request_async (self->uri, self->content_type, self->modified / G_USEC_PER_SEC, pixels,
                                    self->picture_cancellable, picture_ready, g_object_ref (self));
}

/**
 * luma_files_item_forget_picture:
 *
 * The file can't be seen any more: whatever is still wanted for it can wait
 * until it comes back. A picture that is already there stays.
 */
void
luma_files_item_forget_picture (LumaFilesItem *self)
{
  g_return_if_fail (LUMA_FILES_IS_ITEM (self));

  g_cancellable_cancel (self->picture_cancellable);
  g_clear_object (&self->picture_cancellable);
  g_clear_handle_id (&self->retry_id, g_source_remove);
  /* No answer is for good: a program that can read the file may arrive. */
  if (self->picture_state != LUMA_FILES_PICTURE_READY)
    self->picture_state = LUMA_FILES_PICTURE_NONE;
  self->picture_pixels = 0;
}

LumaFilesPictureState luma_files_item_get_picture_state (LumaFilesItem *self) { return self->picture_state; }
/**
 * luma_files_item_get_picture:
 *
 * Returns: (nullable) (type filename): the picture's own file
 */
const char *luma_files_item_get_picture (LumaFilesItem *self) { return self->picture != NULL ? self->picture->path : NULL; }
/**
 * luma_files_item_get_picture_size:
 * @width: (out): its width, 0 without a picture
 * @height: (out): its height
 *
 * Known before the picture is decoded, so the tile never changes shape.
 */
void
luma_files_item_get_picture_size (LumaFilesItem *self, int *width, int *height)
{
  *width = self->picture != NULL ? self->picture->width : 0;
  *height = self->picture != NULL ? self->picture->height : 0;
}
gboolean luma_files_item_picture_has_alpha (LumaFilesItem *self)
{
  return self->picture != NULL && self->picture->has_alpha && self->content_type != NULL &&
         g_str_has_prefix (self->content_type, "image/");
}
gboolean luma_files_item_picture_is_page (LumaFilesItem *self) { return luma_files_picture_is_page (self->content_type); }
