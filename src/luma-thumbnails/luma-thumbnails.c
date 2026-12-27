/* SPDX-License-Identifier: Apache-2.0 */
/* org.projectluma.Thumbnails1: makes a file's picture for whoever shows files.
 *
 * The bus starts it with the first request, and it leaves when there has been
 * nothing to do for a while. It opens no file itself. Each picture is made by
 * a process of its own (this program with --make), which runs the format's
 * thumbnailer in gnome-desktop's sandbox: no network, no home folder, only
 * the one file, read only. That process has a control group of its own: what
 * takes too long or too much memory is ended with everything it started, and
 * the others don't notice. Such a file is noted as having no picture until it
 * changes, so a broken one is tried once. */
#define _GNU_SOURCE
#define GNOME_DESKTOP_USE_UNSTABLE_API

#include <gio/gio.h>
#include <glib-unix.h>
#include <glib/gstdio.h>
#include <libgnome-desktop/gnome-desktop-thumbnail.h>
#include <locale.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <unistd.h>

#define NAME "org.projectluma.Thumbnails1"
#define PATH "/org/projectluma/Thumbnails1"

/* A file written this recently is probably still being written. */
#define SETTLE_SECONDS 3
#define QUEUE_LIMIT 256
/* For one picture, or an eighth of a small computer's memory. */
#define JOB_BYTES (G_GUINT64_CONSTANT (640) << 20)

static int limit_seconds = 15;
static int idle_seconds = 20;
static int at_once = 2;

enum { MADE = 0, NO_PICTURE = 1, NOT_SUPPORTED = 3, BUSY = 4 };

/* ── The process that makes one picture ──────────────────────────────────── */

static GnomeDesktopThumbnailSize
size_for (int pixels)
{
  return pixels <= 128 ? GNOME_DESKTOP_THUMBNAIL_SIZE_NORMAL
       : pixels <= 256 ? GNOME_DESKTOP_THUMBNAIL_SIZE_LARGE
       : pixels <= 512 ? GNOME_DESKTOP_THUMBNAIL_SIZE_XLARGE : GNOME_DESKTOP_THUMBNAIL_SIZE_XXLARGE;
}

static int
make (const char *uri, const char *content_type, int pixels, gboolean only_note_failure)
{
  g_autoptr (GFile) file = g_file_new_for_uri (uri);
  g_autoptr (GFileInfo) info = NULL;
  g_autoptr (GnomeDesktopThumbnailFactory) factory = NULL;
  g_autoptr (GdkPixbuf) picture = NULL;
  g_autoptr (GError) error = NULL;
  g_autofree char *made = NULL, *stamp = NULL;
  time_t modified, now = time (NULL);

  /* No dumps of what was in people's files. */
  setrlimit (RLIMIT_CORE, &(struct rlimit) { 0, 0 });

  info = g_file_query_info (file, G_FILE_ATTRIBUTE_TIME_MODIFIED, G_FILE_QUERY_INFO_NONE, NULL, &error);
  if (info == NULL)
    {
      g_printerr ("%s\n", error->message);
      return NO_PICTURE;
    }
  modified = g_file_info_get_attribute_uint64 (info, G_FILE_ATTRIBUTE_TIME_MODIFIED);
  factory = gnome_desktop_thumbnail_factory_new (size_for (pixels));
  if (only_note_failure)
    {
      gnome_desktop_thumbnail_factory_create_failed_thumbnail (factory, uri, modified, NULL, NULL);
      return NO_PICTURE;
    }
  made = gnome_desktop_thumbnail_factory_lookup (factory, uri, modified);
  if (made != NULL)
    return MADE;
  if (gnome_desktop_thumbnail_factory_has_valid_failed_thumbnail (factory, uri, modified))
    return NO_PICTURE;
  if (!gnome_desktop_thumbnail_factory_can_thumbnail (factory, uri, content_type, modified))
    return NOT_SUPPORTED;
  if (now >= modified && now - modified < SETTLE_SECONDS)
    return BUSY;

  picture = gnome_desktop_thumbnail_factory_generate_thumbnail (factory, uri, content_type, NULL, &error);
  if (picture == NULL)
    {
      g_printerr ("%s\n", error != NULL ? error->message : "no picture");
      gnome_desktop_thumbnail_factory_create_failed_thumbnail (factory, uri, modified, NULL, NULL);
      return NO_PICTURE;
    }
  g_clear_error (&error);
  /* The saved file gets this; whoever has the pixbuf in hand reads it too. */
  stamp = g_strdup_printf ("%" G_GINT64_FORMAT, (gint64) modified);
  gdk_pixbuf_set_option (picture, "tEXt::Thumb::MTime", stamp);
  gnome_desktop_thumbnail_factory_save_thumbnail (factory, picture, uri, modified, NULL, &error);
  if (error != NULL)
    {
      g_printerr ("%s\n", error->message);
      return NO_PICTURE;
    }
  return MADE;
}

/* ── The service ─────────────────────────────────────────────────────────── */

typedef struct
{
  char *key;
  char *uri;
  char *content_type;
  int pixels;
  GPtrArray *calls; /* GDBusMethodInvocation: everybody who asked for it */
  GSubprocess *process;
  char *scratch;
  char *group;
  guint limit_id;
  gboolean over;
  gboolean noting;
} Job;

static GMainLoop *loop;
static GHashTable *jobs;             /* key -> Job, waiting and running */
static GQueue waiting = G_QUEUE_INIT; /* Job; the newest is wanted most */
static GHashTable *senders;          /* unique name -> watch id */
static guint running;
static guint idle_id;
static char *self_path;
static GDBusConnection *connection;
static gboolean leaving;
static GnomeDesktopThumbnailFactory *formats; /* only asked which formats there are */

static void start_jobs (void);

/* Give the name up first: a request from now on starts the next one of us,
 * and one that was already on its way is still answered. */
static gboolean
leave (gpointer data)
{
  g_autoptr (GVariant) reply = NULL;

  idle_id = 0;
  leaving = TRUE;
  reply = g_dbus_connection_call_sync (connection, "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                                       "ReleaseName", g_variant_new ("(s)", NAME), NULL, G_DBUS_CALL_FLAGS_NONE,
                                       1000, NULL, NULL);
  while (g_main_context_iteration (NULL, FALSE))
    ;
  if (g_hash_table_size (jobs) == 0)
    g_main_loop_quit (loop);
  return G_SOURCE_REMOVE;
}

static void
note_idle (void)
{
  g_clear_handle_id (&idle_id, g_source_remove);
  if (g_hash_table_size (jobs) > 0)
    return;
  if (leaving)
    g_main_loop_quit (loop);
  else
    idle_id = g_timeout_add_seconds (idle_seconds, leave, NULL);
}

/* ── A control group for each picture ────────────────────────────────────── */

static char *groups; /* our unit's own group, where the unit lets us make more */

static gboolean
write_to (const char *folder, const char *name, const char *text)
{
  g_autofree char *path = g_build_filename (folder, name, NULL);
  int fd = open (path, O_WRONLY | O_CLOEXEC);
  gboolean ok = fd >= 0 && write (fd, text, strlen (text)) == (gssize) strlen (text);

  if (fd >= 0)
    close (fd);
  return ok;
}

/* Delegate= and DelegateSubgroup=main in the unit put us in a group beside
 * which others can be made. Without them (a test, another init) pictures
 * have the unit's or no limit, and still their time and their sandbox. */
static void
find_groups (void)
{
  g_autofree char *text = NULL;
  g_autofree char *path = NULL;

  if (!g_file_get_contents ("/proc/self/cgroup", &text, NULL, NULL) || !g_str_has_prefix (text, "0::/"))
    return;
  g_strchomp (text);
  if (!g_str_has_suffix (text, ".service/main"))
    return;
  path = g_strconcat ("/sys/fs/cgroup", text + 3, NULL);
  path[strlen (path) - strlen ("/main")] = '\0';
  if (write_to (path, "cgroup.subtree_control", "+memory"))
    groups = g_steal_pointer (&path);
  else
    g_message ("No memory limit for each picture: %s", g_strerror (errno));
}

static char *
new_group (void)
{
  static guint serial;
  g_autofree char *path = NULL;
  g_autofree char *bytes = NULL;
  guint64 memory = (guint64) sysconf (_SC_PHYS_PAGES) * (guint64) sysconf (_SC_PAGESIZE);

  if (groups == NULL)
    return NULL;
  path = g_strdup_printf ("%s/picture-%u", groups, ++serial);
  if (mkdir (path, 0755) != 0)
    return NULL;
  bytes = g_strdup_printf ("%" G_GUINT64_FORMAT, MIN (JOB_BYTES, memory / 8));
  write_to (path, "memory.max", bytes);
  write_to (path, "memory.swap.max", "0");
  write_to (path, "memory.oom.group", "1");
  return g_steal_pointer (&path);
}

/* Empty within moments of being ended. */
static gboolean
drop_group (gpointer path)
{
  return rmdir (path) != 0 && errno == EBUSY ? G_SOURCE_CONTINUE : G_SOURCE_REMOVE;
}

static void
end_group (char *path)
{
  if (path == NULL)
    return;
  write_to (path, "cgroup.kill", "1");
  if (rmdir (path) == 0)
    g_free (path);
  else
    g_timeout_add_full (G_PRIORITY_LOW, 50, drop_group, path, g_free);
}

static void
remove_tree (const char *path)
{
  g_autoptr (GDir) dir = g_dir_open (path, 0, NULL);
  const char *name;

  while (dir != NULL && (name = g_dir_read_name (dir)) != NULL)
    {
      g_autofree char *child = g_build_filename (path, name, NULL);

      if (g_file_test (child, G_FILE_TEST_IS_DIR) && !g_file_test (child, G_FILE_TEST_IS_SYMLINK))
        remove_tree (child);
      else
        g_unlink (child);
    }
  g_rmdir (path);
}

static void
job_free (Job *job)
{
  g_clear_handle_id (&job->limit_id, g_source_remove);
  if (job->scratch != NULL)
    remove_tree (job->scratch);
  g_free (job->scratch);
  end_group (g_steal_pointer (&job->group));
  g_clear_object (&job->process);
  g_ptr_array_unref (job->calls);
  g_free (job->key);
  g_free (job->uri);
  g_free (job->content_type);
  g_free (job);
}

static void
answer (Job *job, int status)
{
  for (guint i = 0; i < job->calls->len; i++)
    {
      GDBusMethodInvocation *call = g_object_ref (job->calls->pdata[i]);

      if (status == MADE)
        g_dbus_method_invocation_return_value (call, NULL);
      else if (status == BUSY)
        g_dbus_method_invocation_return_dbus_error (call, NAME ".Error.Busy", "The file is still being written");
      else if (status == NOT_SUPPORTED)
        g_dbus_method_invocation_return_dbus_error (call, NAME ".Error.NotSupported", "Nothing makes pictures of this kind of file");
      else
        g_dbus_method_invocation_return_dbus_error (call, NAME ".Error.Failed", "This file has no picture");
    }
  g_ptr_array_set_size (job->calls, 0);
}

static gboolean run (Job *job);

static void
ended (GObject *source, GAsyncResult *result, gpointer data)
{
  Job *job = data;
  GSubprocess *process = G_SUBPROCESS (source);
  int status;

  g_subprocess_wait_finish (process, result, NULL);
  running--;
  g_clear_handle_id (&job->limit_id, g_source_remove);
  status = g_subprocess_get_if_exited (process) ? g_subprocess_get_exit_status (process) : -1;

  /* Ended from outside, or by its own fault: it could not leave the note. */
  if (!job->noting && status != MADE && status != NO_PICTURE && status != NOT_SUPPORTED && status != BUSY)
    {
      g_message ("No picture of %s: %s", job->content_type, job->over ? "it took too long" : "it took too much memory, or crashed");
      job->noting = TRUE;
      if (run (job))
        return;
    }
  answer (job, status);
  g_hash_table_remove (jobs, job->key);
  start_jobs ();
  note_idle ();
}

static gboolean
too_long (gpointer data)
{
  Job *job = data;

  job->limit_id = 0;
  job->over = TRUE;
  /* The sandbox dies with its parent, and everything in it with the sandbox. */
  g_subprocess_force_exit (job->process);
  if (job->group != NULL)
    write_to (job->group, "cgroup.kill", "1");
  return G_SOURCE_REMOVE;
}

/* Between fork and exec: system calls only. */
static void
child_setup (gpointer procs)
{
  int fd;

  prctl (PR_SET_PDEATHSIG, SIGKILL);
  if (procs == NULL || (fd = open (procs, O_WRONLY | O_CLOEXEC)) < 0)
    return;
  (void) !write (fd, "0", 1);
  close (fd);
}

static gboolean
run (Job *job)
{
  g_autoptr (GSubprocessLauncher) launcher = g_subprocess_launcher_new (G_SUBPROCESS_FLAGS_STDERR_SILENCE | G_SUBPROCESS_FLAGS_STDOUT_SILENCE);
  g_autofree char *pixels = g_strdup_printf ("%d", job->pixels);
  g_autoptr (GError) error = NULL;

  g_clear_object (&job->process);
  if (job->scratch == NULL)
    job->scratch = g_dir_make_tmp ("luma-thumbnails-XXXXXX", &error);
  if (job->scratch != NULL)
    g_subprocess_launcher_setenv (launcher, "TMPDIR", job->scratch, TRUE);
  end_group (g_steal_pointer (&job->group));
  job->group = new_group ();
  g_subprocess_launcher_set_child_setup (launcher, child_setup, job->group != NULL
                                         ? g_build_filename (job->group, "cgroup.procs", NULL) : NULL, g_free);
  g_clear_error (&error);
  job->process = g_subprocess_launcher_spawn (launcher, &error, self_path, job->noting ? "--note" : "--make",
                                              job->uri, job->content_type, pixels, NULL);
  if (job->process == NULL)
    {
      g_warning ("Cannot start: %s", error->message);
      return FALSE;
    }
  running++;
  job->limit_id = g_timeout_add_seconds (limit_seconds, too_long, job);
  g_subprocess_wait_async (job->process, NULL, ended, job);
  return TRUE;
}

static void
start_jobs (void)
{
  while (running < (guint) at_once && !g_queue_is_empty (&waiting))
    {
      Job *job = g_queue_pop_head (&waiting);

      if (!run (job))
        {
          answer (job, NO_PICTURE);
          g_hash_table_remove (jobs, job->key);
        }
    }
}

/* Whoever asked has gone: nobody needs what is still waiting for it. */
static void
sender_vanished (GDBusConnection *bus, const char *name, gpointer data)
{
  GList *next;

  for (GList *l = waiting.head; l != NULL; l = next)
    {
      Job *job = l->data;

      next = l->next;
      for (guint i = job->calls->len; i > 0; i--)
        if (g_strcmp0 (g_dbus_method_invocation_get_sender (job->calls->pdata[i - 1]), name) == 0)
          g_ptr_array_remove_index (job->calls, i - 1);
      if (job->calls->len == 0)
        {
          g_queue_delete_link (&waiting, l);
          g_hash_table_remove (jobs, job->key);
        }
    }
  g_bus_unwatch_name (GPOINTER_TO_UINT (g_hash_table_lookup (senders, name)));
  g_hash_table_remove (senders, name);
  note_idle ();
}

static void
called (GDBusConnection *bus, const char *sender, const char *path, const char *interface, const char *method,
        GVariant *arguments, GDBusMethodInvocation *call, gpointer data)
{
  const char *uri, *content_type;
  g_autofree char *key = NULL, *scheme = NULL;
  gint64 modified;
  guint32 pixels;
  Job *job;

  g_variant_get (arguments, "(&s&sxu)", &uri, &content_type, &modified, &pixels);
  scheme = g_uri_parse_scheme (uri);
  if (scheme == NULL || pixels == 0 || pixels > 1024 || *content_type == '\0')
    {
      g_dbus_method_invocation_return_error_literal (call, G_DBUS_ERROR, G_DBUS_ERROR_INVALID_ARGS,
                                                     "Create takes a URI, a content type, a time and 1 to 1024 pixels");
      return;
    }
  if (!gnome_desktop_thumbnail_factory_can_thumbnail (formats, "file:///", content_type, 1))
    {
      note_idle ();
      g_dbus_method_invocation_return_dbus_error (call, NAME ".Error.NotSupported", "Nothing makes pictures of this kind of file");
      return;
    }
  if (!g_hash_table_contains (senders, sender))
    {
      guint watch = g_bus_watch_name_on_connection (bus, sender, G_BUS_NAME_WATCHER_FLAGS_NONE, NULL,
                                                    sender_vanished, NULL, NULL);
      g_hash_table_insert (senders, g_strdup (sender), GUINT_TO_POINTER (watch));
    }

  key = g_strdup_printf ("%d %" G_GINT64_FORMAT " %s", (int) size_for (pixels), modified, uri);
  job = g_hash_table_lookup (jobs, key);
  if (job == NULL)
    {
      if (g_queue_get_length (&waiting) >= QUEUE_LIMIT)
        {
          g_dbus_method_invocation_return_dbus_error (call, NAME ".Error.Busy", "Too much is waiting");
          return;
        }
      job = g_new0 (Job, 1);
      job->key = g_strdup (key);
      job->uri = g_strdup (uri);
      job->content_type = g_strdup (content_type);
      job->pixels = pixels;
      job->calls = g_ptr_array_new_with_free_func (g_object_unref);
      g_hash_table_insert (jobs, job->key, job);
      g_queue_push_head (&waiting, job);
    }
  g_ptr_array_add (job->calls, g_object_ref (call));
  g_clear_handle_id (&idle_id, g_source_remove);
  start_jobs ();
  note_idle ();
}

static const char introspection[] =
  "<node><interface name='" NAME "'>"
  "<method name='Create'><arg name='uri' type='s' direction='in'/><arg name='content_type' type='s' direction='in'/>"
  "<arg name='modified' type='x' direction='in'/><arg name='pixels' type='u' direction='in'/></method>"
  "</interface></node>";

static void
bus_ready (GDBusConnection *bus, const char *name, gpointer data)
{
  static const GDBusInterfaceVTable table = { .method_call = called };
  g_autoptr (GDBusNodeInfo) node = g_dbus_node_info_new_for_xml (introspection, NULL);

  connection = bus;
  g_dbus_connection_register_object (bus, PATH, node->interfaces[0], &table, NULL, NULL, NULL);
}

static void
name_lost (GDBusConnection *bus, const char *name, gpointer data)
{
  if (!leaving)
    g_main_loop_quit (loop);
}

static gboolean
stop (gpointer data)
{
  g_main_loop_quit (loop);
  return G_SOURCE_CONTINUE;
}

int
main (int argc, char **argv)
{
  static gboolean create, note;
  static char **rest;
  static const GOptionEntry options[] = {
    { "make", 0, 0, G_OPTION_ARG_NONE, &create, "Make the picture of one file: URI TYPE PIXELS", NULL },
    { "note", 0, 0, G_OPTION_ARG_NONE, &note, "Note that a file has no picture: URI TYPE PIXELS", NULL },
    { "limit", 0, 0, G_OPTION_ARG_INT, &limit_seconds, "Seconds one picture may take", "N" },
    { "idle", 0, 0, G_OPTION_ARG_INT, &idle_seconds, "Seconds without work before leaving", "N" },
    { "at-once", 0, 0, G_OPTION_ARG_INT, &at_once, "Pictures made at the same time", "N" },
    { G_OPTION_REMAINING, 0, 0, G_OPTION_ARG_STRING_ARRAY, &rest, NULL, NULL },
    { NULL },
  };
  g_autoptr (GOptionContext) context = g_option_context_new (NULL);
  g_autoptr (GError) error = NULL;
  guint owner;

  setlocale (LC_ALL, "");
  if (g_get_num_processors () < 4)
    at_once = 1;
  g_option_context_add_main_entries (context, options, NULL);
  if (!g_option_context_parse (context, &argc, &argv, &error))
    {
      g_printerr ("%s\n", error->message);
      return 2;
    }
  if (create || note)
    {
      if (rest == NULL || g_strv_length (rest) != 3)
        return 2;
      return make (rest[0], rest[1], atoi (rest[2]), note);
    }

  find_groups ();
  self_path = g_file_read_link ("/proc/self/exe", NULL);
  loop = g_main_loop_new (NULL, FALSE);
  jobs = g_hash_table_new_full (g_str_hash, g_str_equal, NULL, (GDestroyNotify) job_free);
  senders = g_hash_table_new_full (g_str_hash, g_str_equal, g_free, NULL);
  g_unix_signal_add (SIGTERM, stop, NULL);
  g_unix_signal_add (SIGINT, stop, NULL);
  formats = gnome_desktop_thumbnail_factory_new (GNOME_DESKTOP_THUMBNAIL_SIZE_LARGE);
  owner = g_bus_own_name (G_BUS_TYPE_SESSION, NAME, G_BUS_NAME_OWNER_FLAGS_NONE, bus_ready, NULL, name_lost, NULL, NULL);
  note_idle ();
  g_main_loop_run (loop);

  if (!leaving)
    g_bus_unown_name (owner);
  g_hash_table_unref (jobs); /* ends what still runs: PR_SET_PDEATHSIG */
  return 0;
}
