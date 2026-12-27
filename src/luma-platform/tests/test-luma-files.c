/* SPDX-License-Identifier: Apache-2.0 */
#include "luma-files.h"

#include <glib/gstdio.h>
#include <locale.h>
#include <string.h>

static void
until (gboolean (*done) (gpointer), gpointer data)
{
  gint64 end = g_get_monotonic_time () + 10 * G_USEC_PER_SEC;

  while (!done (data))
    {
      g_assert_cmpint (g_get_monotonic_time (), <, end);
      if (!g_main_context_iteration (NULL, FALSE))
        g_usleep (1000);
    }
}

static void
write_file (const char *folder, const char *name, gsize size, gint64 age)
{
  g_autofree char *path = g_build_filename (folder, name, NULL);
  g_autofree char *bytes = g_malloc0 (size + 1);
  g_autoptr (GFile) file = g_file_new_for_path (path);
  GError *error = NULL;

  g_file_set_contents (path, bytes, size, &error);
  g_assert_no_error (error);
  g_file_set_attribute_uint64 (file, "time::modified", g_get_real_time () / G_USEC_PER_SEC - age,
                               G_FILE_QUERY_INFO_NONE, NULL, &error);
  g_assert_no_error (error);
}

static void
test_rules (void)
{
  static const struct { guint64 size; const char *text; } sizes[] = {
    { 61, "61 bytes" }, { 53000000, "53\302\240MB" }, { 70000, "70\302\240kB" },
    { 688500, "688.5\302\240kB" }, { 2100000, "2.1\302\240MB" },
  };
  g_autofree char *name = luma_files_shown_name ("ubuntu-image.img.crdownload");
  g_autofree char *part = luma_files_shown_name (".part");
  gint64 now = 1000 * G_USEC_PER_SEC;

  g_assert_cmpstr (name, ==, "ubuntu-image.img");
  g_assert_cmpstr (part, ==, ".part");
  g_assert_cmpint (luma_files_state ("a.iso.part", now - 5 * G_USEC_PER_SEC, now), ==, LUMA_FILES_STATE_DOWNLOADING);
  g_assert_cmpint (luma_files_state ("a.iso.part", now - 600 * G_USEC_PER_SEC, now), ==, LUMA_FILES_STATE_UNFINISHED);
  g_assert_cmpint (luma_files_state ("a.iso", now, now), ==, LUMA_FILES_STATE_COMPLETE);
  for (guint i = 0; i < G_N_ELEMENTS (sizes); i++)
    {
      g_autofree char *text = luma_files_format_size (sizes[i].size);
      g_autofree char *want = g_strdup (sizes[i].text);
      /* GLib decides which space it is. */
      g_strdelimit (g_strcanon (text, "0123456789.bytesMBk", ' '), " ", ' ');
      g_strcanon (want, "0123456789.bytesMBk", ' ');
      g_assert_cmpstr (text, ==, want);
    }
  {
    g_autofree char *folder = luma_files_caption (TRUE, -1, 5, LUMA_FILES_STATE_COMPLETE);
    g_autofree char *one = luma_files_caption (TRUE, -1, 1, LUMA_FILES_STATE_COMPLETE);
    g_autofree char *unknown = luma_files_caption (TRUE, -1, -1, LUMA_FILES_STATE_COMPLETE);
    g_autofree char *loading = luma_files_caption (FALSE, 53000000, -1, LUMA_FILES_STATE_DOWNLOADING);

    g_assert_cmpstr (folder, ==, "5 items");
    g_assert_cmpstr (one, ==, "1 item");
    g_assert_cmpstr (unknown, ==, "");
    g_assert_true (g_str_has_prefix (loading, "Downloading, 53"));
  }
  g_assert_cmpstr (luma_files_app_mark ("notes.MD"), ==, "org.projectluma.Notes");
  g_assert_null (luma_files_app_mark ("README"));
  g_assert_cmpint (luma_files_mark ("video/mp4"), ==, LUMA_FILES_MARK_PLAY);
  g_assert_true (luma_files_picture_is_page ("application/pdf"));
  g_assert_false (luma_files_picture_is_page ("image/png"));
}

static char *
menu_ids (guint n, const char *const *available)
{
  g_autoptr (GVariant) menu = g_variant_ref_sink (luma_files_menu (n, available));
  GString *text = g_string_new (NULL);

  for (gsize i = 0; i < g_variant_n_children (menu); i++)
    {
      g_autoptr (GVariant) group = g_variant_get_child_value (menu, i);

      g_string_append (text, i > 0 ? "| " : "");
      for (gsize j = 0; j < g_variant_n_children (group); j++)
        {
          const char *id, *label, *key;
          g_variant_get_child (group, j, "(&s&s&s)", &id, &label, &key);
          g_assert_null (strchr (label, '_'));
          g_string_append_printf (text, "%s ", id);
        }
    }
  return g_string_free (text, FALSE);
}

static void
test_menu (void)
{
  static const char *const all[] = { "open-with", "quick-look", "cut", "copy", "move-to", "copy-to", "rename",
                                     "compress", "trash", "show", "properties", NULL };
  static const char *const few[] = { "copy", "trash", NULL };
  g_autofree char *one = menu_ids (1, all), *two = menu_ids (2, all), *some = menu_ids (1, few), *none = menu_ids (0, all);

  g_assert_cmpstr (one, ==, "open-with quick-look | cut copy move-to copy-to | rename compress trash | show properties ");
  g_assert_cmpstr (two, ==, "open-with | cut copy move-to copy-to | compress trash | show properties ");
  g_assert_cmpstr (some, ==, "copy | trash ");
  g_assert_cmpstr (none, ==, "");
}

static gboolean loaded (gpointer folder) { return luma_files_folder_get_loaded (folder); }

static char *
order (LumaFilesFolder *folder)
{
  GString *text = g_string_new (NULL);

  for (guint i = 0; i < g_list_model_get_n_items (G_LIST_MODEL (folder)); i++)
    {
      g_autoptr (LumaFilesItem) item = g_list_model_get_item (G_LIST_MODEL (folder), i);
      g_string_append_printf (text, "%s%s", i > 0 ? " " : "", luma_files_item_get_name (item));
    }
  return g_string_free (text, FALSE);
}

typedef struct { LumaFilesFolder *folder; const char *want; } Want;
static gboolean
has_order (gpointer data)
{
  Want *want = data;
  g_autofree char *now = order (want->folder);
  return g_strcmp0 (now, want->want) == 0;
}

static void count_signal (gpointer object, guint *count) { (*count)++; }
static void
note_change (GListModel *model, guint at, guint removed, guint added, GString *text)
{
  g_string_append_printf (text, "%u-%u+%u ", at, removed, added);
}
static gboolean counted (gpointer item) { return luma_files_item_get_n_items (item) >= 0; }
static gboolean grown (gpointer item) { return luma_files_item_get_size (item) == 5000; }
static gboolean missing (gpointer folder) { return luma_files_folder_is_missing (folder); }

static void
test_folder (void)
{
  g_autofree char *path = g_dir_make_tmp ("luma-files-XXXXXX", NULL);
  g_autofree char *sub = g_build_filename (path, "Invoices", NULL);
  g_autofree char *hidden = g_build_filename (sub, ".hidden", NULL);
  g_autoptr (GFile) file = g_file_new_for_path (path);
  g_autoptr (LumaFilesFolder) folder = luma_files_folder_new (file);
  g_autoptr (LumaFilesItem) download = NULL, directory = NULL;
  g_autoptr (GPtrArray) newest = NULL;
  g_auto (GStrv) names = NULL, uris = NULL;
  g_autoptr (GString) changes = g_string_new (NULL);
  g_autoptr (GFile) sub_file = g_file_new_for_path (sub);
  g_autofree char *text = NULL;
  guint told = 0;

  write_file (path, "file10.txt", 10, 100);
  write_file (path, "file9.txt", 9000, 300);
  write_file (path, ".hidden", 1, 0);
  write_file (path, "backup~", 1, 0);
  write_file (path, "disc.img.part", 1000, 0);
  g_assert_cmpint (g_mkdir (sub, 0700), ==, 0);
  write_file (sub, "a", 1, 0);
  g_file_set_contents (hidden, "", 0, NULL);
  g_file_set_attribute_uint64 (sub_file, "time::modified", g_get_real_time () / G_USEC_PER_SEC - 200, 0, NULL, NULL);

  luma_files_folder_start (folder);
  g_assert_cmpuint (g_list_model_get_n_items (G_LIST_MODEL (folder)), ==, 0);
  until (loaded, folder);

  /* By date a folder stands where its date puts it. */
  text = order (folder);
  g_assert_cmpstr (text, ==, "disc.img.part file10.txt Invoices file9.txt");
  g_assert_cmpint (luma_files_folder_get_size (folder), ==, 10010);
  /* By name folders come first, and 9 before 10. */
  luma_files_folder_set_sort (folder, LUMA_FILES_SORT_NAME);
  g_clear_pointer (&text, g_free);
  text = order (folder);
  g_assert_cmpstr (text, ==, "Invoices disc.img.part file9.txt file10.txt");
  luma_files_folder_set_sort (folder, LUMA_FILES_SORT_SIZE);
  g_clear_pointer (&text, g_free);
  text = order (folder);
  g_assert_cmpstr (text, ==, "Invoices file9.txt disc.img.part file10.txt");
  luma_files_folder_set_sort (folder, LUMA_FILES_SORT_MODIFIED);
  g_assert_cmpint (luma_files_folder_find_name (folder, "FILE", 2), ==, 3);
  g_assert_cmpint (luma_files_folder_find_name (folder, "file", 4), ==, 1);
  g_assert_cmpint (luma_files_folder_find_name (folder, "x", 0), ==, -1);
  /* All at once, for a view of thousands; and the newest, whatever the order. */
  luma_files_folder_set_sort (folder, LUMA_FILES_SORT_NAME);
  names = luma_files_folder_dup_names (folder, 0, G_MAXUINT);
  uris = luma_files_folder_dup_uris (folder, 0, 3);
  newest = luma_files_folder_get_newest (folder, 2);
  g_assert_cmpuint (g_strv_length (names), ==, 4);
  g_assert_cmpuint (g_strv_length (uris), ==, 3);
  g_assert_cmpint (luma_files_folder_find (folder, uris[2]), ==, 2);
  g_assert_cmpuint (newest->len, ==, 2);
  g_assert_cmpstr (luma_files_item_get_name (newest->pdata[0]), ==, "disc.img.part");
  g_assert_cmpstr (luma_files_item_get_name (newest->pdata[1]), ==, "file10.txt");
  g_assert_cmpint (luma_files_folder_get_size_of (folder, (const char * const *) uris), ==, 10000);
  luma_files_folder_set_sort (folder, LUMA_FILES_SORT_MODIFIED);

  directory = g_list_model_get_item (G_LIST_MODEL (folder), 2);
  luma_files_item_count (directory);
  until (counted, directory);
  g_assert_cmpint (luma_files_item_get_n_items (directory), ==, 1);

  /* A download that grows is the same item in the same place: it says that it
   * changed, and the list says nothing. */
  download = g_list_model_get_item (G_LIST_MODEL (folder), 0);
  g_assert_cmpint (luma_files_item_get_state (download), ==, LUMA_FILES_STATE_DOWNLOADING);
  g_signal_connect (download, "changed", G_CALLBACK (count_signal), &told);
  g_signal_connect (folder, "items-changed", G_CALLBACK (note_change), changes);
  write_file (path, "disc.img.part", 5000, 0);
  until (grown, download);
  g_assert_cmpuint (told, >, 0);
  g_assert_cmpstr (changes->str, ==, "");

  /* One new file is one new row. */
  write_file (path, "new.txt", 5, 150);
  until (has_order, &(Want) { folder, "disc.img.part file10.txt new.txt Invoices file9.txt" });
  g_assert_cmpstr (changes->str, ==, "2-0+1 ");

  /* The end of the download: the name changes, and the row goes with it. */
  {
    g_autofree char *from = g_build_filename (path, "disc.img.part", NULL), *to = g_build_filename (path, "disc.img", NULL);
    g_assert_cmpint (g_rename (from, to), ==, 0);
    until (has_order, &(Want) { folder, "disc.img file10.txt new.txt Invoices file9.txt" });
  }

  /* The folder goes while it is open. */
  {
    g_autofree char *command = g_strdup_printf ("rm -r '%s'", path);
    g_assert_cmpint (system (command), ==, 0);
    until (has_order, &(Want) { folder, "" });
    until (missing, folder);
  }
}

static void
test_many (void)
{
  g_autofree char *path = g_dir_make_tmp ("luma-files-XXXXXX", NULL);
  g_autoptr (GFile) file = g_file_new_for_path (path);
  g_autoptr (LumaFilesFolder) folder = luma_files_folder_new (file);
  gint64 longest = 0;
  g_autofree char *command = g_strdup_printf ("rm -r '%s'", path);

  for (guint i = 0; i < 5000; i++)
    {
      g_autofree char *name = g_strdup_printf ("%s/file %u.txt", path, i * 7919 % 5000);
      g_file_set_contents (name, "", 0, NULL);
    }
  luma_files_folder_set_sort (folder, LUMA_FILES_SORT_NAME);
  luma_files_folder_start (folder);
  while (!luma_files_folder_get_loaded (folder))
    {
      gint64 before = g_get_monotonic_time ();
      gboolean did = g_main_context_iteration (NULL, FALSE);
      longest = MAX (longest, g_get_monotonic_time () - before);
      if (!did)
        g_usleep (200);
    }
  g_assert_cmpuint (g_list_model_get_n_items (G_LIST_MODEL (folder)), ==, 5000);
  g_test_message ("longest turn of the main loop: %.1f ms", longest / 1000.);
  g_print ("# 5000 files: longest turn of the main loop %.1f ms\n", longest / 1000.);
  if (g_test_perf ())
    g_assert_cmpint (longest, <, 16000);
  for (guint i = 0; i < 5000; i += 999)
    {
      g_autoptr (LumaFilesItem) item = g_list_model_get_item (G_LIST_MODEL (folder), i);
      g_autofree char *want = g_strdup_printf ("file %u.txt", i);
      g_assert_cmpstr (luma_files_item_get_name (item), ==, want);
      g_assert_cmpint (luma_files_folder_find (folder, luma_files_item_get_uri (item)), ==, i);
    }
  g_assert_cmpint (system (command), ==, 0);
}

/* ── Pictures ────────────────────────────────────────────────────────────── */

static void
chunk (GByteArray *png, const char *type, const char *data, guint size)
{
  guint8 length[4] = { size >> 24, size >> 16, size >> 8, size }, sum[4] = { 0 };

  g_byte_array_append (png, length, 4);
  g_byte_array_append (png, (const guint8 *) type, 4);
  g_byte_array_append (png, (const guint8 *) data, size);
  g_byte_array_append (png, sum, 4);
}

static void
put_entry (const char *flavor, const char *uri, const char *mtime, guint side)
{
  g_autoptr (GByteArray) png = g_byte_array_new ();
  g_autofree char *sum = g_compute_checksum_for_string (G_CHECKSUM_MD5, uri, -1);
  g_autofree char *name = g_strconcat (sum, ".png", NULL);
  g_autofree char *folder = g_build_filename (g_get_user_cache_dir (), "thumbnails", flavor, NULL);
  g_autofree char *path = g_build_filename (folder, name, NULL);
  g_autoptr (GString) note = g_string_new ("Thumb::MTime");
  char header[13] = { 0, 0, side >> 8, side, 0, 0, side >> 8, side, 8, 6 };

  g_byte_array_append (png, (const guint8 *) "\x89PNG\r\n\x1a\n", 8);
  chunk (png, "IHDR", header, 13);
  g_string_append_len (note, "\0", 1);
  g_string_append (note, mtime);
  chunk (png, "tEXt", note->str, note->len);
  chunk (png, "IDAT", "", 0);
  g_mkdir_with_parents (folder, 0700);
  g_assert_true (g_file_set_contents (path, (const char *) png->data, png->len, NULL));
}

typedef struct { gboolean done; LumaFilesPicture *picture; GError *error; } Answer;
static gboolean answered (gpointer data) { return ((Answer *) data)->done; }
static void
got (GObject *source, GAsyncResult *result, gpointer data)
{
  Answer *answer = data;
  answer->picture = luma_files_picture_request_finish (result, &answer->error);
  answer->done = TRUE;
}

static guint asked;
static void
service_call (GDBusConnection *bus, const char *sender, const char *path, const char *interface, const char *method,
              GVariant *arguments, GDBusMethodInvocation *call, gpointer data)
{
  const char *uri, *type;
  gint64 modified;
  guint32 pixels;
  g_autofree char *stamp = NULL;

  asked++;
  g_variant_get (arguments, "(&s&sxu)", &uri, &type, &modified, &pixels);
  if (g_str_has_suffix (uri, "busy.png"))
    {
      g_dbus_method_invocation_return_dbus_error (call, "org.projectluma.Thumbnails1.Error.Busy", "later");
      return;
    }
  stamp = g_strdup_printf ("%" G_GINT64_FORMAT, modified);
  put_entry ("large", uri, stamp, 200);
  g_dbus_method_invocation_return_value (call, NULL);
}

static void
own (GDBusConnection *bus)
{
  static const char xml[] =
    "<node><interface name='org.projectluma.Thumbnails1'><method name='Create'><arg type='s'/><arg type='s'/>"
    "<arg type='x'/><arg type='u'/></method></interface></node>";
  static const GDBusInterfaceVTable table = { .method_call = service_call };
  g_autoptr (GDBusNodeInfo) node = g_dbus_node_info_new_for_xml (xml, NULL);
  g_autoptr (GVariant) reply = NULL;

  g_assert_cmpuint (g_dbus_connection_register_object (bus, "/org/projectluma/Thumbnails1", node->interfaces[0],
                                                       &table, NULL, NULL, NULL), >, 0);
  reply = g_dbus_connection_call_sync (bus, "org.freedesktop.DBus", "/", "org.freedesktop.DBus", "RequestName",
                                       g_variant_new ("(su)", "org.projectluma.Thumbnails1", 0), NULL, 0, -1, NULL, NULL);
  g_assert_nonnull (reply);
}

static Answer
ask (const char *uri, gint64 modified, int pixels)
{
  Answer answer = { 0 };
  luma_files_picture_request_async (uri, "image/png", modified, pixels, NULL, got, &answer);
  until (answered, &answer);
  return answer;
}

static void
test_pictures (void)
{
  g_autoptr (GTestDBus) test_bus = g_test_dbus_new (G_TEST_DBUS_NONE);
  g_autoptr (GDBusConnection) bus = NULL;
  Answer answer;

  g_test_dbus_up (test_bus);
  bus = g_bus_get_sync (G_BUS_TYPE_SESSION, NULL, NULL);
  g_dbus_connection_set_exit_on_close (bus, FALSE);
  own (bus);

  /* There, and from the file as it is: nobody is asked. */
  put_entry ("large", "file:///a.png", "77", 256);
  answer = ask ("file:///a.png", 77, 192);
  g_assert_no_error (answer.error);
  g_assert_cmpint (answer.picture->width, ==, 256);
  g_assert_true (answer.picture->has_alpha);
  g_assert_nonnull (strstr (answer.picture->path, "/thumbnails/large/"));
  luma_files_picture_free (answer.picture);
  g_assert_cmpuint (asked, ==, 0);

  /* The file was written since: the old picture doesn't count. */
  answer = ask ("file:///a.png", 78, 192);
  g_assert_no_error (answer.error);
  g_assert_cmpint (answer.picture->width, ==, 200);
  luma_files_picture_free (answer.picture);
  g_assert_cmpuint (asked, ==, 1);

  /* Known to have none, as it is now. */
  put_entry ("fail/gnome-thumbnail-factory", "file:///broken.pdf", "5", 1);
  answer = ask ("file:///broken.pdf", 5, 192);
  g_assert_error (answer.error, G_IO_ERROR, G_IO_ERROR_FAILED);
  g_clear_error (&answer.error);
  g_assert_cmpuint (asked, ==, 1);

  answer = ask ("file:///busy.png", 5, 192);
  g_assert_error (answer.error, G_IO_ERROR, G_IO_ERROR_BUSY);
  g_clear_error (&answer.error);

  g_dbus_connection_close_sync (bus, NULL, NULL);
  g_clear_object (&bus);
  g_test_dbus_down (test_bus);
}

static void
test_picture_limit (void)
{
  /* The preference counts megabytes. With no Filer here only the rule for
   * remote files is left, and that is worth a check too. */
  g_autoptr (GSettingsSchema) schema =
    g_settings_schema_source_lookup (g_settings_schema_source_get_default (), "org.gnome.nautilus.preferences", TRUE);
  g_autoptr (GFile) here = g_file_new_for_path ("/tmp/a.png");

  g_assert_true (luma_files_picture_allowed (here, "image/png", 8 * 1000 * 1000));
  g_assert_false (luma_files_picture_allowed (here, "inode/directory", 0));
  g_assert_false (luma_files_picture_allowed (here, NULL, 0));
  if (schema != NULL)
    {
      g_assert_false (luma_files_picture_allowed (here, "image/png", G_GUINT64_CONSTANT (60000000)));
      g_assert_true (luma_files_picture_allowed (here, "video/mp4", G_GUINT64_CONSTANT (6000000000)));
    }
}

int
main (int argc, char **argv)
{
  g_autofree char *cache = g_dir_make_tmp ("luma-files-cache-XXXXXX", NULL);

  g_setenv ("XDG_CACHE_HOME", cache, TRUE);
  g_setenv ("GSETTINGS_BACKEND", "memory", TRUE);
  g_setenv ("LC_ALL", "C.UTF-8", TRUE);
  setlocale (LC_ALL, "");
  g_test_init (&argc, &argv, NULL);
  g_test_add_func ("/files/rules", test_rules);
  g_test_add_func ("/files/menu", test_menu);
  g_test_add_func ("/files/folder", test_folder);
  g_test_add_func ("/files/many", test_many);
  g_test_add_func ("/files/pictures", test_pictures);
  g_test_add_func ("/files/picture-limit", test_picture_limit);
  return g_test_run ();
}
