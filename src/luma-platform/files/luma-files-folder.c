/* SPDX-License-Identifier: Apache-2.0 */
#include "luma-files-private.h"

#include <string.h>

/* A folder's files, in order. Reading, asking after single files and sorting
 * a fresh batch happen in threads; the main loop only puts pointers in place.
 * A change on disk is a look at the files it names, not a new reading. */

/* How long the first files of a slow folder may keep people waiting. */
#define FIRST_FILES_USEC (300 * 1000)
/* Something came or went: soon. The same file grew again: once a second. */
#define NEWS_MS 60
#define GROWTH_MS 1000
/* More names than this in one go: read the folder again instead. */
#define MANY_NAMES 256
#define STATE_SECONDS 15

struct _LumaFilesFolder
{
  GObject parent_instance;

  GFile *file;
  char *shown_name;
  GIcon *icon;
  LumaFilesSort sort;

  GPtrArray *items;    /* LumaFilesItem, in order */
  GHashTable *by_uri;  /* uri (the item's) -> LumaFilesItem */
  gboolean started;
  gboolean loaded;
  GError *problem;
  gint64 size;

  GFileMonitor *monitor;
  GCancellable *reading;
  GHashTable *names;   /* GFile: what changed since the last look */
  GCancellable *asking;
  guint look_id;
  gint64 look_at;
  gint64 looked_at;
  gboolean read_again;
  guint state_id;
};

enum { CHANGED, N_SIGNALS };
static guint signals[N_SIGNALS];

static void list_model_init (GListModelInterface *iface);
static void read_folder (LumaFilesFolder *self);
static void look_soon (LumaFilesFolder *self, guint ms);
static void on_monitor (GFileMonitor *monitor, GFile *file, GFile *other, GFileMonitorEvent event, gpointer data);

G_DEFINE_FINAL_TYPE_WITH_CODE (LumaFilesFolder, luma_files_folder, G_TYPE_OBJECT,
                               G_IMPLEMENT_INTERFACE (G_TYPE_LIST_MODEL, list_model_init))

static GType get_item_type (GListModel *model) { return LUMA_FILES_TYPE_ITEM; }
static guint get_n_items (GListModel *model) { return LUMA_FILES_FOLDER (model)->items->len; }
static gpointer
get_item (GListModel *model, guint position)
{
  LumaFilesFolder *self = LUMA_FILES_FOLDER (model);
  return position < self->items->len ? g_object_ref (self->items->pdata[position]) : NULL;
}

static void
list_model_init (GListModelInterface *iface)
{
  iface->get_item_type = get_item_type;
  iface->get_n_items = get_n_items;
  iface->get_item = get_item;
}

static void
luma_files_folder_dispose (GObject *object)
{
  LumaFilesFolder *self = LUMA_FILES_FOLDER (object);

  luma_files_folder_stop (self);
  G_OBJECT_CLASS (luma_files_folder_parent_class)->dispose (object);
}

static void
luma_files_folder_finalize (GObject *object)
{
  LumaFilesFolder *self = LUMA_FILES_FOLDER (object);

  g_clear_object (&self->file);
  g_clear_object (&self->icon);
  g_free (self->shown_name);
  g_clear_error (&self->problem);
  g_hash_table_unref (self->by_uri);
  g_ptr_array_unref (self->items);
  g_hash_table_unref (self->names);
  G_OBJECT_CLASS (luma_files_folder_parent_class)->finalize (object);
}

static void
luma_files_folder_class_init (LumaFilesFolderClass *klass)
{
  GObjectClass *object_class = G_OBJECT_CLASS (klass);

  object_class->dispose = luma_files_folder_dispose;
  object_class->finalize = luma_files_folder_finalize;
  /**
   * LumaFilesFolder::changed:
   *
   * The folder's name, count, size or state is not what it was. The files
   * themselves say so with #GListModel::items-changed and #LumaFilesItem::changed.
   */
  signals[CHANGED] = g_signal_new ("changed", G_TYPE_FROM_CLASS (klass), G_SIGNAL_RUN_LAST,
                                   0, NULL, NULL, NULL, G_TYPE_NONE, 0);
}

static void
luma_files_folder_init (LumaFilesFolder *self)
{
  self->items = g_ptr_array_new_with_free_func (g_object_unref);
  self->by_uri = g_hash_table_new (g_str_hash, g_str_equal);
  self->names = g_hash_table_new_full (g_file_hash, (GEqualFunc) g_file_equal, g_object_unref, NULL);
}

/**
 * luma_files_folder_new:
 * @file: the folder
 *
 * Returns: (transfer full): the folder, empty until luma_files_folder_start()
 */
LumaFilesFolder *
luma_files_folder_new (GFile *file)
{
  LumaFilesFolder *self = g_object_new (LUMA_FILES_TYPE_FOLDER, NULL);

  self->file = g_object_ref (file);
  self->shown_name = g_file_get_basename (file);
  return self;
}

static int
compare (gconstpointer a, gconstpointer b, gpointer sort)
{
  return luma_files_item_compare ((gpointer) a, (gpointer) b, GPOINTER_TO_INT (sort));
}

static gboolean
downloads_end (gpointer data)
{
  LumaFilesFolder *self = data;
  gboolean running = FALSE;

  for (guint i = 0; i < self->items->len; i++)
    running |= _luma_files_item_state_passed (self->items->pdata[i]);
  if (running)
    return G_SOURCE_CONTINUE;
  self->state_id = 0;
  return G_SOURCE_REMOVE;
}

/* Make @items (in order, owned) what the folder holds. Files that were there
 * before are the same objects, so a view keeps their cards. */
static void
put (LumaFilesFolder *self, GPtrArray *items)
{
  g_autoptr (GPtrArray) old = self->items;
  guint start = 0, end = 0, shorter = MIN (old->len, items->len);
  gboolean running = FALSE;

  while (start < shorter && old->pdata[start] == items->pdata[start])
    start++;
  while (end < shorter - start && old->pdata[old->len - 1 - end] == items->pdata[items->len - 1 - end])
    end++;

  self->items = items;
  g_hash_table_remove_all (self->by_uri);
  self->size = 0;
  for (guint i = 0; i < items->len; i++)
    {
      LumaFilesItem *item = items->pdata[i];

      g_hash_table_insert (self->by_uri, (gpointer) luma_files_item_get_uri (item), item);
      self->size += MAX (luma_files_item_get_size (item), 0);
      running |= luma_files_item_get_state (item) == LUMA_FILES_STATE_DOWNLOADING;
    }
  if (running && self->state_id == 0)
    self->state_id = g_timeout_add_seconds (STATE_SECONDS, downloads_end, self);
  if (start != old->len || start != items->len)
    g_list_model_items_changed (G_LIST_MODEL (self), start, old->len - start - end, items->len - start - end);
  g_signal_emit (self, signals[CHANGED], 0);
}

static GPtrArray *
new_items (guint size)
{
  return g_ptr_array_new_full (size, g_object_unref);
}

/* ── Reading the whole folder ────────────────────────────────────────────── */

typedef struct
{
  LumaFilesFolder *folder; /* the main loop's: gone once @cancellable is cancelled */
  GFile *file;
  GCancellable *cancellable;
  GPtrArray *items;
  GFileInfo *about;
  GError *problem;
  LumaFilesSort sort;
  gboolean last;
  GWeakRef *watcher; /* for the monitor: the folder, when there is none yet */
  GFileMonitor *monitor;
} Batch;

static void
watcher_free (GWeakRef *watcher)
{
  g_weak_ref_clear (watcher);
  g_free (watcher);
}

static void
batch_free (Batch *batch)
{
  g_clear_object (&batch->file);
  g_clear_object (&batch->cancellable);
  g_clear_pointer (&batch->items, g_ptr_array_unref);
  g_clear_object (&batch->about);
  g_clear_error (&batch->problem);
  g_clear_pointer (&batch->watcher, watcher_free);
  g_clear_object (&batch->monitor);
  g_free (batch);
}

/* Main loop: a part of a first reading joins what is there; a complete one
 * (a second reading) replaces it. */
static gboolean
batch_arrived (gpointer data)
{
  Batch *batch = data;
  g_autoptr (LumaFilesFolder) self = NULL;
  GPtrArray *items;

  if (g_cancellable_is_cancelled (batch->cancellable))
    return G_SOURCE_REMOVE;
  self = g_object_ref (batch->folder);

  if (batch->about != NULL)
    {
      const char *name = g_file_info_get_attribute_string (batch->about, G_FILE_ATTRIBUTE_STANDARD_DISPLAY_NAME);
      GObject *icon = g_file_info_get_attribute_object (batch->about, G_FILE_ATTRIBUTE_STANDARD_ICON);

      if (name != NULL)
        {
          g_free (self->shown_name);
          self->shown_name = g_strdup (name);
        }
      if (icon != NULL)
        g_set_object (&self->icon, G_ICON (icon));
    }

  for (guint i = 0; i < batch->items->len; i++)
    {
      LumaFilesItem *known = g_hash_table_lookup (self->by_uri, luma_files_item_get_uri (batch->items->pdata[i]));

      if (known == NULL)
        continue;
      _luma_files_item_absorb (known, batch->items->pdata[i]);
      g_object_unref (batch->items->pdata[i]);
      batch->items->pdata[i] = g_object_ref (known);
    }
  items = g_steal_pointer (&batch->items);
  if (!self->loaded)
    for (guint i = 0; i < self->items->len; i++)
      g_ptr_array_add (items, g_object_ref (self->items->pdata[i]));
  g_ptr_array_sort_values_with_data (items, compare, GINT_TO_POINTER (self->sort));

  g_clear_error (&self->problem);
  if (batch->last)
    {
      self->problem = g_steal_pointer (&batch->problem);
      self->loaded = TRUE;
      g_clear_object (&self->reading);
    }
  put (self, items);
  if (batch->last && g_hash_table_size (self->names) > 0)
    look_soon (self, NEWS_MS);
  return G_SOURCE_REMOVE;
}

static gboolean
watch_arrived (gpointer data)
{
  Batch *batch = data;

  if (g_cancellable_is_cancelled (batch->cancellable))
    g_file_monitor_cancel (batch->monitor);
  else
    g_set_object (&batch->folder->monitor, batch->monitor);
  return G_SOURCE_REMOVE;
}

/* A folder on a network that is gone answers nothing, not even this: so it is
 * asked here, after something else of it was answered. The changes arrive on
 * the main loop, those of now included. */
static void
watch (Batch *from)
{
  GFileMonitor *monitor = g_file_monitor_directory (from->file, G_FILE_MONITOR_WATCH_MOVES,
                                                    from->cancellable, NULL);
  Batch *batch;

  if (monitor == NULL)
    return;
  g_signal_connect_data (monitor, "changed", G_CALLBACK (on_monitor), g_steal_pointer (&from->watcher),
                         (GClosureNotify) (GCallback) watcher_free, 0);
  batch = g_new0 (Batch, 1);
  batch->folder = from->folder;
  batch->cancellable = g_object_ref (from->cancellable);
  batch->monitor = monitor;
  g_idle_add_full (G_PRIORITY_DEFAULT, watch_arrived, batch, (GDestroyNotify) batch_free);
}

static void
batch_send (Batch *from, gboolean last)
{
  Batch *batch = g_new0 (Batch, 1);

  batch->folder = from->folder;
  batch->cancellable = g_object_ref (from->cancellable);
  batch->items = from->items;
  from->items = new_items (64);
  batch->about = g_steal_pointer (&from->about);
  batch->problem = g_steal_pointer (&from->problem);
  batch->last = last;
  g_idle_add_full (G_PRIORITY_DEFAULT, batch_arrived, batch, (GDestroyNotify) batch_free);
}

static gpointer
read_thread (gpointer data)
{
  Batch *batch = data;
  GFile *file = batch->file;
  g_autoptr (GFileEnumerator) children = NULL;
  gint64 sent = g_get_monotonic_time ();
  gboolean first = !batch->last;

  batch->about = g_file_query_info (file, "standard::display-name,standard::icon", G_FILE_QUERY_INFO_NONE,
                                    batch->cancellable, NULL);
  if (batch->watcher != NULL)
    watch (batch);
  children = g_file_enumerate_children (file, LUMA_FILES_ATTRIBUTES, G_FILE_QUERY_INFO_NONE,
                                        batch->cancellable, &batch->problem);
  while (children != NULL)
    {
      g_autoptr (GFileInfo) info = g_file_enumerator_next_file (children, batch->cancellable, &batch->problem);
      g_autoptr (GFile) child = NULL;

      if (info == NULL)
        break;
      if (g_file_info_get_attribute_boolean (info, "standard::is-hidden") ||
          g_file_info_get_attribute_boolean (info, "standard::is-backup"))
        continue;
      child = g_file_get_child (file, g_file_info_get_name (info));
      g_ptr_array_add (batch->items, luma_files_item_new (child, info));
      if (first && batch->items->len > 0 && g_get_monotonic_time () - sent > FIRST_FILES_USEC)
        {
          batch_send (batch, FALSE);
          sent = g_get_monotonic_time ();
        }
    }
  /* Sorted here, the main loop's sort finds almost nothing to do. */
  g_ptr_array_sort_values_with_data (batch->items, compare, GINT_TO_POINTER (batch->sort));
  batch_send (batch, TRUE);
  batch_free (batch);
  return NULL;
}

static void
read_folder (LumaFilesFolder *self)
{
  Batch *batch = g_new0 (Batch, 1);

  g_cancellable_cancel (self->reading);
  g_clear_object (&self->reading);
  self->reading = g_cancellable_new ();
  self->read_again = FALSE;
  g_hash_table_remove_all (self->names);

  batch->folder = self;
  batch->file = g_object_ref (self->file);
  batch->cancellable = g_object_ref (self->reading);
  batch->items = new_items (64);
  batch->sort = self->sort;
  batch->last = self->loaded;
  if (self->monitor == NULL)
    {
      batch->watcher = g_new0 (GWeakRef, 1);
      g_weak_ref_init (batch->watcher, self);
    }
  g_thread_unref (g_thread_new ("luma-files-read", read_thread, batch));
}

/* ── Looking at single files ─────────────────────────────────────────────── */

typedef struct
{
  GPtrArray *files;
  GPtrArray *infos; /* GFileInfo or NULL, the file at the same place */
} Look;

static void
look_free (Look *look)
{
  g_ptr_array_unref (look->files);
  g_ptr_array_unref (look->infos);
  g_free (look);
}

static void
maybe_unref (gpointer object)
{
  if (object != NULL)
    g_object_unref (object);
}

static void
look_thread (GTask *task, gpointer source, gpointer data, GCancellable *cancellable)
{
  Look *look = data;

  for (guint i = 0; i < look->files->len; i++)
    {
      GFileInfo *info = g_file_query_info (look->files->pdata[i], LUMA_FILES_ATTRIBUTES, G_FILE_QUERY_INFO_NONE,
                                           cancellable, NULL);

      if (info != NULL && (g_file_info_get_attribute_boolean (info, "standard::is-hidden") ||
                           g_file_info_get_attribute_boolean (info, "standard::is-backup")))
        g_clear_object (&info);
      g_ptr_array_add (look->infos, info);
    }
  g_task_return_boolean (task, TRUE);
}

static void
looked (GObject *source, GAsyncResult *result, gpointer user_data)
{
  LumaFilesFolder *self = LUMA_FILES_FOLDER (source);
  Look *look = g_task_get_task_data (G_TASK (result));
  g_autoptr (GHashTable) gone = NULL;
  GPtrArray *items;
  GPtrArray *fresh;

  if (!g_task_propagate_boolean (G_TASK (result), NULL))
    return;
  g_clear_object (&self->asking);
  self->looked_at = g_get_monotonic_time ();

  gone = g_hash_table_new (NULL, NULL);
  fresh = new_items (look->files->len);
  for (guint i = 0; i < look->files->len; i++)
    {
      g_autofree char *uri = g_file_get_uri (look->files->pdata[i]);
      LumaFilesItem *known = g_hash_table_lookup (self->by_uri, uri);
      LumaFilesItem *item = NULL;

      if (known != NULL)
        g_hash_table_add (gone, known);
      if (look->infos->pdata[i] == NULL)
        continue;
      item = luma_files_item_new (look->files->pdata[i], look->infos->pdata[i]);
      if (known != NULL)
        {
          _luma_files_item_absorb (known, item);
          g_object_unref (item);
          item = g_object_ref (known);
        }
      g_ptr_array_add (fresh, item);
    }
  g_ptr_array_sort_values_with_data (fresh, compare, GINT_TO_POINTER (self->sort));

  items = new_items (self->items->len + fresh->len);
  for (guint i = 0, j = 0; i < self->items->len || j < fresh->len;)
    {
      LumaFilesItem *a = i < self->items->len ? self->items->pdata[i] : NULL;
      LumaFilesItem *b = j < fresh->len ? fresh->pdata[j] : NULL;

      if (a != NULL && g_hash_table_contains (gone, a))
        {
          i++;
          continue;
        }
      if (b == NULL || (a != NULL && luma_files_item_compare (a, b, self->sort) <= 0))
        {
          g_ptr_array_add (items, g_object_ref (a));
          i++;
        }
      else
        {
          g_ptr_array_add (items, g_object_ref (b));
          j++;
        }
    }
  g_ptr_array_unref (fresh);
  put (self, items);
  if (g_hash_table_size (self->names) > 0)
    look_soon (self, NEWS_MS);
}

static gboolean
look_now (gpointer data)
{
  LumaFilesFolder *self = data;
  g_autoptr (GTask) task = NULL;
  Look *look;
  GHashTableIter iter;
  gpointer file;

  self->look_id = 0;
  if (self->reading != NULL && !self->read_again)
    return G_SOURCE_REMOVE; /* the end of the reading looks */
  if (self->read_again || g_hash_table_size (self->names) > MANY_NAMES)
    {
      g_cancellable_cancel (self->asking);
      g_clear_object (&self->asking);
      read_folder (self);
      return G_SOURCE_REMOVE;
    }
  if (self->asking != NULL)
    return G_SOURCE_REMOVE; /* the answer looks again */

  look = g_new0 (Look, 1);
  look->files = g_ptr_array_new_with_free_func (g_object_unref);
  look->infos = g_ptr_array_new_with_free_func (maybe_unref);
  g_hash_table_iter_init (&iter, self->names);
  while (g_hash_table_iter_next (&iter, &file, NULL))
    g_ptr_array_add (look->files, g_object_ref (file));
  g_hash_table_remove_all (self->names);

  self->asking = g_cancellable_new ();
  task = g_task_new (self, self->asking, looked, NULL);
  g_task_set_task_data (task, look, (GDestroyNotify) look_free);
  g_task_run_in_thread (task, look_thread);
  return G_SOURCE_REMOVE;
}

static void
look_soon (LumaFilesFolder *self, guint ms)
{
  gint64 at = g_get_monotonic_time () + ms * 1000;

  if (self->look_id != 0 && self->look_at <= at)
    return;
  g_clear_handle_id (&self->look_id, g_source_remove);
  self->look_at = at;
  self->look_id = g_timeout_add (ms, look_now, self);
}

static void
on_monitor (GFileMonitor *monitor, GFile *file, GFile *other, GFileMonitorEvent event, gpointer data)
{
  g_autoptr (LumaFilesFolder) self = g_weak_ref_get (data);
  guint wait = NEWS_MS;

  if (self == NULL || !self->started)
    return;
  if (g_file_equal (file, self->file))
    {
      /* The folder itself went, or came back. */
      if (event != G_FILE_MONITOR_EVENT_ATTRIBUTE_CHANGED)
        {
          self->read_again = TRUE;
          look_soon (self, NEWS_MS);
        }
      return;
    }
  if (event == G_FILE_MONITOR_EVENT_CHANGED || event == G_FILE_MONITOR_EVENT_ATTRIBUTE_CHANGED)
    {
      gint64 since = (g_get_monotonic_time () - self->looked_at) / 1000;
      wait = since >= GROWTH_MS ? NEWS_MS : GROWTH_MS - since;
    }
  g_hash_table_add (self->names, g_object_ref (file));
  if (other != NULL)
    g_hash_table_add (self->names, g_object_ref (other));
  look_soon (self, wait);
}

/**
 * luma_files_folder_start:
 *
 * Read the folder and keep up with it. Returns at once; the files follow.
 */
void
luma_files_folder_start (LumaFilesFolder *self)
{
  g_return_if_fail (LUMA_FILES_IS_FOLDER (self));

  if (self->started)
    return;
  self->started = TRUE;
  read_folder (self);
}

/**
 * luma_files_folder_stop:
 *
 * Stop watching. What was read stays; luma_files_folder_start() catches up.
 */
void
luma_files_folder_stop (LumaFilesFolder *self)
{
  g_return_if_fail (LUMA_FILES_IS_FOLDER (self));

  self->started = FALSE;
  if (self->monitor != NULL)
    {
      g_file_monitor_cancel (self->monitor);
      g_clear_object (&self->monitor);
    }
  g_cancellable_cancel (self->reading);
  g_clear_object (&self->reading);
  g_cancellable_cancel (self->asking);
  g_clear_object (&self->asking);
  g_clear_handle_id (&self->look_id, g_source_remove);
  g_clear_handle_id (&self->state_id, g_source_remove);
  g_hash_table_remove_all (self->names);
}

/**
 * luma_files_folder_get_file:
 *
 * Returns: (transfer none): where it is
 */
GFile *luma_files_folder_get_file (LumaFilesFolder *self) { return self->file; }
const char *luma_files_folder_get_shown_name (LumaFilesFolder *self) { return self->shown_name; }
/**
 * luma_files_folder_get_icon:
 *
 * Returns: (transfer none) (nullable): the folder's own icon
 */
GIcon *luma_files_folder_get_icon (LumaFilesFolder *self) { return self->icon; }
gboolean luma_files_folder_get_loaded (LumaFilesFolder *self) { return self->loaded; }
/**
 * luma_files_folder_is_missing:
 *
 * Returns: whether the folder was read and is not there
 */
gboolean luma_files_folder_is_missing (LumaFilesFolder *self)
{
  return g_error_matches (self->problem, G_IO_ERROR, G_IO_ERROR_NOT_FOUND) ||
         g_error_matches (self->problem, G_IO_ERROR, G_IO_ERROR_NOT_MOUNTED);
}
/**
 * luma_files_folder_get_problem:
 *
 * Returns: (nullable): why the folder can't be read, in the system's words
 */
const char *luma_files_folder_get_problem (LumaFilesFolder *self) { return self->problem != NULL ? self->problem->message : NULL; }
LumaFilesSort luma_files_folder_get_sort (LumaFilesFolder *self) { return self->sort; }
/**
 * luma_files_folder_get_size:
 *
 * Returns: the bytes of the files in it, without what its folders hold
 */
gint64 luma_files_folder_get_size (LumaFilesFolder *self) { return self->size; }

void
luma_files_folder_set_sort (LumaFilesFolder *self, LumaFilesSort sort)
{
  GPtrArray *items;

  g_return_if_fail (LUMA_FILES_IS_FOLDER (self));
  if (sort == self->sort)
    return;
  self->sort = sort;
  items = new_items (self->items->len);
  for (guint i = 0; i < self->items->len; i++)
    g_ptr_array_add (items, g_object_ref (self->items->pdata[i]));
  g_ptr_array_sort_values_with_data (items, compare, GINT_TO_POINTER (sort));
  put (self, items);
}

/**
 * luma_files_folder_count_new:
 * @since_usec: a moment, in microseconds since 1970
 *
 * How many files arrived after it. By creation time: a file edited in place
 * did not arrive.
 *
 * Returns: the count, or -1 where the file system can't say
 */
int
luma_files_folder_count_new (LumaFilesFolder *self, gint64 since_usec)
{
  int count = 0;

  g_return_val_if_fail (LUMA_FILES_IS_FOLDER (self), -1);
  for (guint i = 0; i < self->items->len; i++)
    {
      gint64 created = luma_files_item_get_created (self->items->pdata[i]);

      if (created == 0)
        return -1;
      if (created > since_usec)
        count++;
    }
  return count;
}

/**
 * luma_files_folder_find:
 * @uri: a file's address
 *
 * Returns: where in the order it stands, or -1
 */
int
luma_files_folder_find (LumaFilesFolder *self, const char *uri)
{
  LumaFilesItem *item;
  guint position;

  g_return_val_if_fail (LUMA_FILES_IS_FOLDER (self) && uri != NULL, -1);
  item = g_hash_table_lookup (self->by_uri, uri);
  return item != NULL && g_ptr_array_find (self->items, item, &position) ? (int) position : -1;
}

/**
 * luma_files_folder_find_name:
 * @typed: the beginning of a name
 * @from: where to begin looking; it goes round
 *
 * Returns: the next file whose name begins like that, or -1
 */
int
luma_files_folder_find_name (LumaFilesFolder *self, const char *typed, guint from)
{
  g_autofree char *folded = NULL;

  g_return_val_if_fail (LUMA_FILES_IS_FOLDER (self) && typed != NULL, -1);
  folded = g_utf8_casefold (typed, -1);
  for (guint i = 0; i < self->items->len; i++)
    {
      guint at = (from + i) % self->items->len;
      g_autofree char *name = g_utf8_casefold (luma_files_item_get_name (self->items->pdata[at]), -1);

      if (g_str_has_prefix (name, folded))
        return at;
    }
  return -1;
}

static char **
dup_each (LumaFilesFolder *self, guint from, guint n, const char *(*get) (LumaFilesItem *))
{
  GStrvBuilder *all = g_strv_builder_new ();

  from = MIN (from, self->items->len);
  n = MIN (n, self->items->len - from);
  for (guint i = from; i < from + n; i++)
    g_strv_builder_add (all, get (self->items->pdata[i]));
  return g_strv_builder_unref_to_strv (all);
}

/**
 * luma_files_folder_dup_names:
 * @from: the first one
 * @n: how many, at most
 *
 * The shown names in order, in one call: a view that has to know how tall
 * its rows are asks for thousands.
 *
 * Returns: (transfer full): the names
 */
char **
luma_files_folder_dup_names (LumaFilesFolder *self, guint from, guint n)
{
  g_return_val_if_fail (LUMA_FILES_IS_FOLDER (self), NULL);
  return dup_each (self, from, n, luma_files_item_get_shown_name);
}

/**
 * luma_files_folder_dup_uris:
 * @from: the first one
 * @n: how many, at most
 *
 * Returns: (transfer full): the addresses in order
 */
char **
luma_files_folder_dup_uris (LumaFilesFolder *self, guint from, guint n)
{
  g_return_val_if_fail (LUMA_FILES_IS_FOLDER (self), NULL);
  return dup_each (self, from, n, luma_files_item_get_uri);
}

/**
 * luma_files_folder_get_newest:
 * @n: how many
 *
 * The files last modified, newest first, in whatever order the folder is.
 * Folders are left out.
 *
 * Returns: (transfer container) (element-type LumaFilesItem): the files
 */
GPtrArray *
luma_files_folder_get_newest (LumaFilesFolder *self, guint n)
{
  GPtrArray *newest = g_ptr_array_new_with_free_func (g_object_unref);

  g_return_val_if_fail (LUMA_FILES_IS_FOLDER (self), newest);
  for (guint i = 0; i < self->items->len; i++)
    {
      LumaFilesItem *item = self->items->pdata[i];
      guint at = newest->len;

      if (luma_files_item_is_folder (item))
        continue;
      while (at > 0 && luma_files_item_compare (item, newest->pdata[at - 1], LUMA_FILES_SORT_MODIFIED) < 0)
        at--;
      if (at >= n)
        continue;
      g_ptr_array_insert (newest, at, g_object_ref (item));
      if (newest->len > n)
        g_ptr_array_remove_index (newest, n);
    }
  return newest;
}

/**
 * luma_files_folder_get_size_of:
 * @uris: (array zero-terminated=1): some of its files
 *
 * Returns: the bytes of these files; folders count nothing
 */
gint64
luma_files_folder_get_size_of (LumaFilesFolder *self, const char * const *uris)
{
  gint64 size = 0;

  g_return_val_if_fail (LUMA_FILES_IS_FOLDER (self) && uris != NULL, 0);
  for (; *uris != NULL; uris++)
    {
      LumaFilesItem *item = g_hash_table_lookup (self->by_uri, *uris);

      if (item != NULL && !luma_files_item_is_folder (item))
        size += MAX (luma_files_item_get_size (item), 0);
    }
  return size;
}
