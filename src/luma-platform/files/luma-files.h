/* SPDX-License-Identifier: Apache-2.0 */
/* How a file looks, is called and is ordered, for everything that shows files.
 *
 * Filer (GTK) and the folders of the Dock (St, in GNOME Shell) draw with
 * different toolkits. What they draw is decided here, once: the drawing and
 * its marks, the caption, the shown name, the order, the words of the menu,
 * and where a file's picture comes from. GIO only, no toolkit. */
#pragma once

#include <gio/gio.h>
#include "luma-files-tokens.h"

G_BEGIN_DECLS

/**
 * LUMA_FILES_ATTRIBUTES:
 *
 * What luma_files_item_new() needs to know about a file.
 */
#define LUMA_FILES_ATTRIBUTES \
  "standard::name,standard::display-name,standard::type,standard::content-type,standard::icon," \
  "standard::is-hidden,standard::is-backup,standard::is-symlink,standard::size," \
  "time::modified,time::modified-usec,time::created,time::created-usec," \
  "metadata::custom-icon,metadata::custom-icon-name"

typedef enum
{
  LUMA_FILES_MARK_NONE,
  LUMA_FILES_MARK_PLAY,
  LUMA_FILES_MARK_MUSIC,
} LumaFilesMark;

/**
 * LumaFilesState:
 * @LUMA_FILES_STATE_COMPLETE: an ordinary file
 * @LUMA_FILES_STATE_DOWNLOADING: a browser is still writing it
 * @LUMA_FILES_STATE_UNFINISHED: a browser began it and nothing writes it now
 */
typedef enum
{
  LUMA_FILES_STATE_COMPLETE,
  LUMA_FILES_STATE_DOWNLOADING,
  LUMA_FILES_STATE_UNFINISHED,
} LumaFilesState;

typedef enum
{
  LUMA_FILES_SORT_MODIFIED,       /* newest first */
  LUMA_FILES_SORT_MODIFIED_FIRST, /* oldest first */
  LUMA_FILES_SORT_NAME,
  LUMA_FILES_SORT_NAME_REVERSED,
  LUMA_FILES_SORT_SIZE,
  LUMA_FILES_SORT_TYPE,
} LumaFilesSort;

typedef enum
{
  LUMA_FILES_PICTURE_NONE,    /* not asked for, or the file can have none */
  LUMA_FILES_PICTURE_WAITING,
  LUMA_FILES_PICTURE_READY,
  LUMA_FILES_PICTURE_FAILED,
} LumaFilesPictureState;

/* ── Rules ───────────────────────────────────────────────────────────────── */

char          *luma_files_shown_name          (const char *name);
LumaFilesState luma_files_state               (const char *name, gint64 modified_usec, gint64 now_usec);
GIcon         *luma_files_art                 (const char *name, const char *content_type, GIcon *icon);
const char    *luma_files_app_mark            (const char *name);
LumaFilesMark  luma_files_mark                (const char *content_type);
gboolean       luma_files_picture_is_page     (const char *content_type);
char          *luma_files_caption             (gboolean is_folder, gint64 size, int n_items, LumaFilesState state);
char          *luma_files_format_size         (guint64 size);
gboolean       luma_files_sort_groups_folders (LumaFilesSort sort);
char          *luma_files_sort_label          (LumaFilesSort sort);
GVariant      *luma_files_menu                (guint n_selected, const char * const *available);

/* ── One file ────────────────────────────────────────────────────────────── */

#define LUMA_FILES_TYPE_ITEM (luma_files_item_get_type ())
G_DECLARE_FINAL_TYPE (LumaFilesItem, luma_files_item, LUMA_FILES, ITEM, GObject)

LumaFilesItem        *luma_files_item_new               (GFile *file, GFileInfo *info);
GFile                *luma_files_item_get_file          (LumaFilesItem *self);
const char           *luma_files_item_get_uri           (LumaFilesItem *self);
const char           *luma_files_item_get_name          (LumaFilesItem *self);
const char           *luma_files_item_get_shown_name    (LumaFilesItem *self);
const char           *luma_files_item_get_content_type  (LumaFilesItem *self);
GIcon                *luma_files_item_get_icon          (LumaFilesItem *self);
const char           *luma_files_item_get_app_mark      (LumaFilesItem *self);
LumaFilesMark         luma_files_item_get_mark          (LumaFilesItem *self);
LumaFilesState        luma_files_item_get_state         (LumaFilesItem *self);
gboolean              luma_files_item_is_folder         (LumaFilesItem *self);
gint64                luma_files_item_get_size          (LumaFilesItem *self);
gint64                luma_files_item_get_modified      (LumaFilesItem *self);
gint64                luma_files_item_get_created       (LumaFilesItem *self);
int                   luma_files_item_get_n_items       (LumaFilesItem *self);
char                 *luma_files_item_dup_caption       (LumaFilesItem *self);
int                   luma_files_item_compare           (LumaFilesItem *a, LumaFilesItem *b, LumaFilesSort sort);
void                  luma_files_item_count             (LumaFilesItem *self);
void                  luma_files_item_request_picture   (LumaFilesItem *self, int pixels);
void                  luma_files_item_forget_picture    (LumaFilesItem *self);
LumaFilesPictureState luma_files_item_get_picture_state (LumaFilesItem *self);
const char           *luma_files_item_get_picture       (LumaFilesItem *self);
void                  luma_files_item_get_picture_size  (LumaFilesItem *self, int *width, int *height);
gboolean              luma_files_item_picture_has_alpha (LumaFilesItem *self);
gboolean              luma_files_item_picture_is_page   (LumaFilesItem *self);

/* ── A folder: a GListModel of LumaFilesItem, in order, kept current ─────── */

#define LUMA_FILES_TYPE_FOLDER (luma_files_folder_get_type ())
G_DECLARE_FINAL_TYPE (LumaFilesFolder, luma_files_folder, LUMA_FILES, FOLDER, GObject)

LumaFilesFolder *luma_files_folder_new            (GFile *file);
void             luma_files_folder_start          (LumaFilesFolder *self);
void             luma_files_folder_stop           (LumaFilesFolder *self);
GFile           *luma_files_folder_get_file       (LumaFilesFolder *self);
const char      *luma_files_folder_get_shown_name (LumaFilesFolder *self);
GIcon           *luma_files_folder_get_icon       (LumaFilesFolder *self);
gboolean         luma_files_folder_get_loaded     (LumaFilesFolder *self);
gboolean         luma_files_folder_is_missing     (LumaFilesFolder *self);
const char      *luma_files_folder_get_problem    (LumaFilesFolder *self);
void             luma_files_folder_set_sort       (LumaFilesFolder *self, LumaFilesSort sort);
LumaFilesSort    luma_files_folder_get_sort       (LumaFilesFolder *self);
gint64           luma_files_folder_get_size       (LumaFilesFolder *self);
int              luma_files_folder_count_new      (LumaFilesFolder *self, gint64 since_usec);
int              luma_files_folder_find           (LumaFilesFolder *self, const char *uri);
int              luma_files_folder_find_name      (LumaFilesFolder *self, const char *typed, guint from);
char           **luma_files_folder_dup_names      (LumaFilesFolder *self, guint from, guint n);
char           **luma_files_folder_dup_uris       (LumaFilesFolder *self, guint from, guint n);
GPtrArray       *luma_files_folder_get_newest     (LumaFilesFolder *self, guint n);
gint64           luma_files_folder_get_size_of    (LumaFilesFolder *self, const char * const *uris);

/* ── Pictures of files ───────────────────────────────────────────────────── */

typedef struct
{
  char    *path;
  int      width;
  int      height;
  gboolean has_alpha;
} LumaFilesPicture;

#define LUMA_FILES_TYPE_PICTURE (luma_files_picture_get_type ())
GType             luma_files_picture_get_type      (void);
LumaFilesPicture *luma_files_picture_copy          (const LumaFilesPicture *picture);
void              luma_files_picture_free          (LumaFilesPicture *picture);
gboolean          luma_files_picture_allowed       (GFile *file, const char *content_type, guint64 size);
void              luma_files_picture_request_async (const char *uri, const char *content_type, gint64 modified,
                                                    int pixels, GCancellable *cancellable,
                                                    GAsyncReadyCallback callback, gpointer user_data);
LumaFilesPicture *luma_files_picture_request_finish (GAsyncResult *result, GError **error);

G_DEFINE_AUTOPTR_CLEANUP_FUNC (LumaFilesPicture, luma_files_picture_free)

G_END_DECLS
