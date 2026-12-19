/* SPDX-License-Identifier: Apache-2.0 */
/* LumaSyncStore (ADR-057 §3.7): the no-portal local mode, and the portal mode against a stand-in portal on a
 * private session bus (signals, errors, the per-label status). */

#include <gio/gio.h>
#include <glib/gstdio.h>
#include <string.h>
#include "luma-sync.h"

static GBytes *
b (const char *s)
{
  return g_bytes_new (s, strlen (s));
}

static gboolean
bytes_is (GBytes *bytes, const char *s)
{
  gsize size;
  const char *data = g_bytes_get_data (bytes, &size);
  return size == strlen (s) && memcmp (data, s, size) == 0;
}

/* ------------------------------------------------------------------ local mode */

static void
test_bad_label (void)
{
  g_autoptr(GError) error = NULL;
  g_autoptr(LumaSyncStore) store = luma_sync_store_new ("Saves!", &error);

  g_assert_null (store);
  g_assert_error (error, LUMA_SYNC_ERROR, LUMA_SYNC_ERROR_INVALID);
}

static void
test_local_records (void)
{
  g_autoptr(GError) error = NULL;
  g_autoptr(LumaSyncStore) store = luma_sync_store_new ("saves", &error);
  g_autoptr(LumaSyncWriteResult) first = NULL, second = NULL, stale = NULL, kept = NULL;
  g_autoptr(LumaSyncRecord) got = NULL;
  g_autoptr(GBytes) v1 = b ("level 1"), v2 = b ("level 2"), v3 = b ("other");
  char *v1_version;

  g_assert_no_error (error);
  first = luma_sync_store_put_sync (store, "slot1", v1, NULL, LUMA_SYNC_CONFLICT_KEEP_BOTH, NULL, &error);
  g_assert_no_error (error);
  g_assert_cmpint (luma_sync_write_result_get_outcome (first), ==, LUMA_SYNC_OUTCOME_LOCAL);
  g_assert_true (luma_sync_store_get_local_only (store));
  g_assert_cmpint (luma_sync_store_refresh_status_sync (store, NULL, &error), ==, LUMA_SYNC_STATUS_UNAVAILABLE);
  v1_version = g_strdup (luma_sync_record_get_version (luma_sync_write_result_get_record (first)));
  g_assert_cmpint (strlen (v1_version), ==, 32);

  second = luma_sync_store_put_sync (store, "slot1", v2, v1_version, LUMA_SYNC_CONFLICT_FAIL, NULL, &error);
  g_assert_cmpint (luma_sync_write_result_get_outcome (second), ==, LUMA_SYNC_OUTCOME_LOCAL);
  stale = luma_sync_store_put_sync (store, "slot1", v3, v1_version, LUMA_SYNC_CONFLICT_FAIL, NULL, &error);
  g_assert_cmpint (luma_sync_write_result_get_outcome (stale), ==, LUMA_SYNC_OUTCOME_CONFLICT);
  g_assert_true (bytes_is (luma_sync_record_get_value (luma_sync_write_result_get_record (stale)), "level 2"));
  kept = luma_sync_store_put_sync (store, "slot1", v3, v1_version, LUMA_SYNC_CONFLICT_KEEP_BOTH, NULL, &error);
  g_assert_cmpint (luma_sync_write_result_get_outcome (kept), ==, LUMA_SYNC_OUTCOME_LOCAL);
  g_assert_cmpuint (luma_sync_record_get_siblings (luma_sync_write_result_get_record (kept))->len, ==, 1);

  /* two versions now (level 2, other); two more fit, a fifth is refused */
  for (int i = 0; i < 3; i++)
    {
      g_autoptr(LumaSyncWriteResult) more = luma_sync_store_put_sync (store, "slot1", v3, v1_version, LUMA_SYNC_CONFLICT_KEEP_BOTH,
                                                                       NULL, &error);
      LumaSyncOutcome want = i < 2 ? LUMA_SYNC_OUTCOME_LOCAL : LUMA_SYNC_OUTCOME_TOO_MANY_SIBLINGS;
      g_assert_cmpint (luma_sync_write_result_get_outcome (more), ==, want);
    }

  got = luma_sync_store_get (store, "slot1", NULL, &error);
  g_assert_nonnull (got);
  g_assert_cmpuint (luma_sync_record_get_siblings (got)->len + 1, ==, LUMA_SYNC_MAX_VERSIONS);
  g_assert_true (luma_sync_record_get_mine (got));
  g_assert_null (luma_sync_store_get (store, "nope", NULL, &error));
  g_assert_no_error (error);

  /* the person picks one: one version left, resolved_by set */
  {
    LumaSyncRecord *sibling = g_ptr_array_index (luma_sync_record_get_siblings (got), 0);
    g_autoptr(LumaSyncWriteResult) resolved = luma_sync_store_resolve_siblings (store, "slot1",
                                                                                luma_sync_record_get_version (sibling), NULL,
                                                                                &error);
    LumaSyncRecord *now = luma_sync_write_result_get_record (resolved);
    g_assert_cmpuint (luma_sync_record_get_siblings (now)->len, ==, 0);
    g_assert_nonnull (luma_sync_record_get_resolved_by (now));
    g_assert_cmpstr (luma_sync_record_get_version (now), !=, luma_sync_record_get_version (sibling));
  }

  /* a stale delete never wins; on the current base it deletes */
  {
    g_autoptr(LumaSyncWriteResult) refused = luma_sync_store_remove_sync (store, "slot1", v1_version, NULL, &error);
    g_autoptr(LumaSyncRecord) current = NULL;
    g_autoptr(LumaSyncWriteResult) deleted = NULL;

    g_assert_cmpint (luma_sync_write_result_get_outcome (refused), ==, LUMA_SYNC_OUTCOME_CONFLICT);
    current = luma_sync_store_get (store, "slot1", NULL, &error);
    deleted = luma_sync_store_remove_sync (store, "slot1", luma_sync_record_get_version (current), NULL, &error);
    g_assert_cmpint (luma_sync_write_result_get_outcome (deleted), ==, LUMA_SYNC_OUTCOME_LOCAL);
    g_assert_null (luma_sync_store_get (store, "slot1", NULL, &error));
  }
  g_free (v1_version);
}

static void
test_local_changes_and_limits (void)
{
  g_autoptr(GError) error = NULL;
  g_autoptr(LumaSyncStore) store = luma_sync_store_new ("library", &error);
  g_autoptr(LumaSyncChanges) all = NULL, again = NULL, rest = NULL;
  g_autoptr(GBytes) small = b ("x");
  g_autoptr(GBytes) huge = g_bytes_new_take (g_malloc0 (256 * 1024 + 1), 256 * 1024 + 1);
  g_autofree char *long_name = g_strnfill (256, 'n');

  for (int i = 0; i < 3; i++)
    {
      g_autofree char *name = g_strdup_printf ("game%d", i);
      g_autoptr(LumaSyncWriteResult) r = luma_sync_store_put_sync (store, name, small, NULL, LUMA_SYNC_CONFLICT_KEEP_BOTH, NULL,
                                                                   &error);
      g_assert_no_error (error);
    }
  all = luma_sync_store_fetch_changes (store, NULL, NULL, &error);
  g_assert_cmpuint (luma_sync_changes_get_records (all)->len, ==, 3);
  again = luma_sync_store_fetch_changes (store, NULL, NULL, &error);
  g_assert_cmpuint (luma_sync_changes_get_records (again)->len, ==, 3);      /* the store never advances a token */
  rest = luma_sync_store_fetch_changes (store, luma_sync_changes_get_token (all), NULL, &error);
  g_assert_cmpuint (luma_sync_changes_get_records (rest)->len, ==, 0);
  g_assert_null (luma_sync_store_fetch_changes (store, "bogus", NULL, &error));
  g_assert_error (error, LUMA_SYNC_ERROR, LUMA_SYNC_ERROR_INVALID);
  g_clear_error (&error);

  g_assert_null (luma_sync_store_put_sync (store, "big", huge, NULL, LUMA_SYNC_CONFLICT_KEEP_BOTH, NULL, &error));
  g_assert_error (error, LUMA_SYNC_ERROR, LUMA_SYNC_ERROR_TOO_LARGE);
  g_clear_error (&error);
  g_assert_null (luma_sync_store_put_sync (store, long_name, small, NULL, LUMA_SYNC_CONFLICT_KEEP_BOTH, NULL, &error));
  g_assert_error (error, LUMA_SYNC_ERROR, LUMA_SYNC_ERROR_TOO_LARGE);
  g_clear_error (&error);
  g_assert_null (luma_sync_store_put_sync (store, "a\tb", small, NULL, LUMA_SYNC_CONFLICT_KEEP_BOTH, NULL, &error));
  g_assert_error (error, LUMA_SYNC_ERROR, LUMA_SYNC_ERROR_INVALID);
  g_clear_error (&error);

  {
    g_autoptr(GPtrArray) listed = luma_sync_store_list (store, "game0", 1, NULL, &error);
    g_assert_cmpuint (listed->len, ==, 1);
    g_assert_cmpstr (luma_sync_record_get_name (g_ptr_array_index (listed, 0)), ==, "game1");
  }
  g_assert_true (luma_sync_store_delete_zone (store, NULL, &error));
  {
    g_autoptr(GPtrArray) listed = luma_sync_store_list (store, NULL, 0, NULL, &error);
    g_autoptr(LumaSyncChanges) reset = NULL;
    g_autoptr(LumaSyncChanges) over = NULL;
    g_assert_cmpuint (listed->len, ==, 0);

    /* the token from before says nothing about the zone there is now: start over */
    reset = luma_sync_store_fetch_changes (store, luma_sync_changes_get_token (all), NULL, &error);
    g_assert_no_error (error);
    g_assert_true (luma_sync_changes_get_reset (reset));
    g_assert_true (luma_sync_changes_get_more (reset));
    g_assert_cmpstr (luma_sync_changes_get_token (reset), ==, "");
    g_assert_cmpuint (luma_sync_changes_get_records (reset)->len, ==, 0);
    over = luma_sync_store_fetch_changes (store, luma_sync_changes_get_token (reset), NULL, &error);
    g_assert_false (luma_sync_changes_get_reset (over));
    g_assert_false (luma_sync_changes_get_more (over));
  }
}

/* Two processes of the app: one resolves or deletes, the other wrote a version the first never read. */
static void
test_local_unseen (void)
{
  g_autoptr(GError) error = NULL;
  g_autoptr(LumaSyncStore) store = luma_sync_store_new ("unseen", &error);
  g_autoptr(LumaSyncStore) other = luma_sync_store_new ("unseen", &error);
  g_autoptr(LumaSyncStore) third = luma_sync_store_new ("unseen", &error);
  g_autoptr(GBytes) one = b ("one"), two = b ("two");
  g_autoptr(LumaSyncWriteResult) mine = NULL, theirs = NULL, refused = NULL, resolved = NULL;
  g_autoptr(LumaSyncWriteResult) older = NULL, newer = NULL, kept = NULL, deleted = NULL;
  g_autoptr(LumaSyncChanges) changes = NULL, rest = NULL;
  const char *keep;

  mine = luma_sync_store_put_sync (store, "slot1", one, NULL, LUMA_SYNC_CONFLICT_KEEP_BOTH, NULL, &error);
  theirs = luma_sync_store_put_sync (other, "slot1", two, NULL, LUMA_SYNC_CONFLICT_KEEP_BOTH, NULL, &error);
  g_assert_no_error (error);
  keep = luma_sync_record_get_version (luma_sync_write_result_get_record (mine));

  refused = luma_sync_store_resolve_siblings (store, "slot1", keep, NULL, &error);
  g_assert_cmpint (luma_sync_write_result_get_outcome (refused), ==, LUMA_SYNC_OUTCOME_CONFLICT);
  g_assert_cmpuint (luma_sync_record_get_siblings (luma_sync_write_result_get_record (refused))->len, ==, 1);

  /* a token from after both says the app has them */
  changes = luma_sync_store_fetch_changes (other, NULL, NULL, &error);
  rest = luma_sync_store_fetch_changes (third, luma_sync_changes_get_token (changes), NULL, &error);
  g_assert_cmpuint (luma_sync_changes_get_records (rest)->len, ==, 0);
  resolved = luma_sync_store_resolve_siblings (third, "slot1", keep, NULL, &error);
  g_assert_cmpint (luma_sync_write_result_get_outcome (resolved), ==, LUMA_SYNC_OUTCOME_LOCAL);
  g_assert_cmpuint (luma_sync_record_get_siblings (luma_sync_write_result_get_record (resolved))->len, ==, 0);

  /* deleting the current version doesn't take the other one either, until the app was given it */
  older = luma_sync_store_put_sync (other, "slot2", two, NULL, LUMA_SYNC_CONFLICT_KEEP_BOTH, NULL, &error);
  g_usleep (5000);
  newer = luma_sync_store_put_sync (store, "slot2", one, NULL, LUMA_SYNC_CONFLICT_KEEP_BOTH, NULL, &error);
  g_assert_no_error (error);
  keep = luma_sync_record_get_version (luma_sync_write_result_get_record (newer));
  kept = luma_sync_store_remove_sync (third, "slot2", keep, NULL, &error);
  g_assert_cmpint (luma_sync_write_result_get_outcome (kept), ==, LUMA_SYNC_OUTCOME_CONFLICT);
  g_assert_cmpuint (luma_sync_record_get_siblings (luma_sync_write_result_get_record (kept))->len, ==, 1);
  deleted = luma_sync_store_remove_sync (third, "slot2", keep, NULL, &error);
  g_assert_cmpint (luma_sync_write_result_get_outcome (deleted), ==, LUMA_SYNC_OUTCOME_LOCAL);
  g_assert_null (luma_sync_store_get (store, "slot2", NULL, &error));
  g_assert_no_error (error);
}

static void
test_local_assets_and_leases (void)
{
  g_autoptr(GError) error = NULL;
  g_autoptr(LumaSyncStore) store = luma_sync_store_new ("saves", &error);
  g_autoptr(GBytes) meta = b ("slot meta"), state = b ("emulator state bytes");
  g_autoptr(LumaSyncWriteResult) made = NULL, with_asset = NULL;
  g_autoptr(LumaSyncAsset) asset = NULL;
  g_autoptr(GBytes) read = NULL;
  g_autoptr(LumaSyncLease) lease = NULL, seen = NULL, none = NULL;
  LumaSyncRecord *record;

  made = luma_sync_store_put_sync (store, "slot2", meta, NULL, LUMA_SYNC_CONFLICT_KEEP_BOTH, NULL, &error);
  with_asset = luma_sync_store_put_asset_bytes (store, "slot2", "state", state,
                                                luma_sync_record_get_version (luma_sync_write_result_get_record (made)),
                                                LUMA_SYNC_ASSET_FLAGS_NONE, NULL, &error);
  g_assert_no_error (error);
  record = luma_sync_write_result_get_record (with_asset);
  g_assert_cmpint (luma_sync_record_get_asset_size (record, "state"), ==, (gint64) g_bytes_get_size (state));
  g_assert_true (luma_sync_record_get_asset_flags (record, "state") & LUMA_SYNC_ASSET_FLAGS_HERE);
  g_assert_cmpint (luma_sync_record_get_asset_size (record, "missing"), ==, -1);
  g_assert_true (bytes_is (luma_sync_record_get_value (record), "slot meta"));

  asset = luma_sync_store_open_asset_sync (store, "slot2", "state", NULL, NULL, &error);
  g_assert_cmpint (luma_sync_asset_get_state (asset), ==, LUMA_SYNC_ASSET_HERE);
  read = luma_sync_asset_read_all (asset, NULL, &error);
  g_assert_true (g_bytes_equal (read, state));
  {
    g_autoptr(LumaSyncAsset) gone = luma_sync_store_open_asset_sync (store, "slot2", "nope", NULL, NULL, &error);
    g_assert_cmpint (luma_sync_asset_get_state (gone), ==, LUMA_SYNC_ASSET_GONE);
  }

  none = luma_sync_store_get_lease (store, "slot2", NULL, &error);
  g_assert_false (luma_sync_lease_get_active (none));
  g_assert_cmpint (luma_sync_lease_get_until_ms (none), ==, 0);
  lease = luma_sync_store_lease (store, "slot2", 60, FALSE, NULL, &error);
  g_assert_true (luma_sync_lease_get_mine (lease) && luma_sync_lease_get_active (lease));
  g_assert_true (luma_sync_store_release (store, "slot2", NULL, &error));
  seen = luma_sync_store_get_lease (store, "slot2", NULL, &error);
  g_assert_false (luma_sync_lease_get_active (seen));
  g_assert_null (luma_sync_lease_get_holder (seen));
  g_assert_null (luma_sync_store_lease (store, "slot2", 3601, FALSE, NULL, &error));
  g_assert_error (error, LUMA_SYNC_ERROR, LUMA_SYNC_ERROR_INVALID);
}

static void
on_put_done (GObject *source, GAsyncResult *result, gpointer data)
{
  g_autoptr(GError) error = NULL;
  g_autoptr(LumaSyncWriteResult) r = luma_sync_store_put_finish (LUMA_SYNC_STORE (source), result, &error);

  g_assert_no_error (error);
  g_assert_cmpint (luma_sync_write_result_get_outcome (r), ==, LUMA_SYNC_OUTCOME_LOCAL);
  g_main_loop_quit (data);
}

static void
test_local_async (void)
{
  g_autoptr(GError) error = NULL;
  g_autoptr(LumaSyncStore) store = luma_sync_store_new ("async", &error);
  g_autoptr(GMainLoop) loop = g_main_loop_new (NULL, FALSE);
  g_autoptr(GBytes) value = b ("async");

  luma_sync_store_put (store, "a", value, NULL, LUMA_SYNC_CONFLICT_KEEP_BOTH, NULL, on_put_done, loop);
  g_main_loop_run (loop);
}

/* ------------------------------------------------------------------ portal mode */

typedef struct
{
  GMainContext *context;
  GMainLoop *loop;
  GDBusConnection *connection;
  GThread *thread;
  char *address;
} FakePortal;

static const char portal_xml[] =
  "<node><interface name='org.projectluma.portal.Sync'>"
  "<method name='GetStatus'><arg type='a{sv}' direction='out'/></method>"
  "<method name='Subscribe'><arg type='as' direction='in'/></method>"
  "<method name='Save'><arg type='s' direction='in'/><arg type='a(says)' direction='in'/><arg type='a{sv}' direction='in'/>"
  "<arg type='aa{sv}' direction='out'/></method>"
  "<method name='Delete'><arg type='s' direction='in'/><arg type='a(ss)' direction='in'/><arg type='a{sv}' direction='in'/>"
  "<arg type='aa{sv}' direction='out'/></method>"
  "<method name='FetchChanges'><arg type='s' direction='in'/><arg type='s' direction='in'/><arg type='a{sv}' direction='in'/>"
  "<arg type='aa{sv}' direction='out'/><arg type='s' direction='out'/><arg type='b' direction='out'/></method>"
  "<method name='Get'><arg type='s' direction='in'/><arg type='s' direction='in'/>"
  "<arg type='b' direction='out'/><arg type='a{sv}' direction='out'/></method>"
  "<method name='List'><arg type='s' direction='in'/><arg type='s' direction='in'/><arg type='u' direction='in'/><arg type='aa{sv}' direction='out'/><arg type='s' direction='out'/></method>"
  "<method name='DeleteZone'><arg type='s' direction='in'/></method>"
  "<property name='version' type='u' access='read'/>"
  "</interface></node>";

/* The account signed in, and the one the app's connection named last; NULL: a Luma that doesn't say. The thread that
 * changes them waits for no call. */
static const char *account, *named;
static int writes[2];
static GSList *slow_calls;
static int slow_count;

static gboolean
fake_refuses (const char *method, GVariant *params, GDBusMethodInvocation *inv)
{
  gboolean options = g_str_equal (method, "Save") || g_str_equal (method, "FetchChanges");
  const char *name = NULL;

  if (account == NULL || g_str_equal (method, "GetStatus") || g_str_equal (method, "Subscribe"))
    return FALSE;
  if (options)
    {
      g_autoptr(GVariant) last = g_variant_get_child_value (params, g_variant_n_children (params) - 1);
      g_assert_true (g_variant_lookup (last, "account", "&s", &name));
      named = g_str_equal (name, account) ? account : "another";
    }
  if (g_strcmp0 (named, account) == 0)
    return FALSE;
  g_dbus_method_invocation_return_dbus_error (inv, "org.projectluma.portal.Sync.Error.AccountChanged", "changed");
  return TRUE;
}

static void
fake_call (GDBusConnection *c G_GNUC_UNUSED, const char *sender G_GNUC_UNUSED, const char *path G_GNUC_UNUSED,
           const char *iface G_GNUC_UNUSED, const char *method, GVariant *params, GDBusMethodInvocation *inv,
           gpointer data G_GNUC_UNUSED)
{
  if (fake_refuses (method, params, inv))
    return;
  if (g_str_equal (method, "FetchChanges"))
    {
      /* Three pages; a token names its account and its page. */
      const char *token;
      g_autofree char *next = NULL;
      int at;
      g_variant_get_child (params, 1, "&s", &token);
      at = *token ? token[strlen (token) - 1] - '0' : 0;
      next = g_strdup_printf ("%s.%d", account, MIN (at + 1, 3));
      if (*token && !g_str_has_prefix (token, account))
        g_dbus_method_invocation_return_value (inv, g_variant_new ("(aa{sv}sb)", NULL, "", TRUE));
      else
        g_dbus_method_invocation_return_value (inv, g_variant_new ("(aa{sv}sb)", NULL, next, at < 2));
    }
  else if (g_str_equal (method, "List"))
    {
      const char *after;
      g_variant_get_child (params, 1, "&s", &after);
      g_dbus_method_invocation_return_value (inv, g_variant_new ("(aa{sv}s)", NULL, *after ? "" : "half"));
    }
  else if (g_str_equal (method, "Get"))
    g_dbus_method_invocation_return_value (inv, g_variant_new ("(ba{sv})", FALSE, NULL));
  else if (g_str_equal (method, "DeleteZone"))
    {
      writes[account[0] == 'b']++;
      g_dbus_method_invocation_return_value (inv, NULL);
    }
  else if (g_str_equal (method, "GetStatus"))
    {
      g_auto(GVariantBuilder) s = G_VARIANT_BUILDER_INIT (G_VARIANT_TYPE_VARDICT);
      const char *labels[] = { "saves", NULL };
      g_variant_builder_add (&s, "{sv}", "status", g_variant_new_string ("available"));
      g_variant_builder_add (&s, "{sv}", "labels", g_variant_new_strv (labels, -1));
      if (account)
        g_variant_builder_add (&s, "{sv}", "account", g_variant_new_string (account));
      g_dbus_method_invocation_return_value (inv, g_variant_new ("(@a{sv})", g_variant_builder_end (&s)));
    }
  else if (g_str_equal (method, "Subscribe"))
    g_dbus_method_invocation_return_value (inv, NULL);
  else if (g_str_equal (method, "Save"))
    {
      g_auto(GVariantBuilder) out = G_VARIANT_BUILDER_INIT (G_VARIANT_TYPE ("aa{sv}"));
      g_auto(GVariantBuilder) r = G_VARIANT_BUILDER_INIT (G_VARIANT_TYPE_VARDICT);
      g_auto(GVariantBuilder) rec = G_VARIANT_BUILDER_INIT (G_VARIANT_TYPE_VARDICT);
      g_autoptr(GVariant) records = g_variant_get_child_value (params, 1);
      const char *name;
      g_variant_get_child (records, 0, "(&s@ays)", &name, NULL, NULL);
      if (g_str_equal (name, "slow"))     /* the service takes its time for it: never answered */
        {
          slow_calls = g_slist_prepend (slow_calls, inv);
          g_atomic_int_inc (&slow_count);
          return;
        }
      if (account)
        writes[account[0] == 'b']++;
      g_variant_builder_add (&rec, "{sv}", "name", g_variant_new_string (name));
      g_variant_builder_add (&rec, "{sv}", "version", g_variant_new_string ("0123456789abcdef0123456789abcdef"));
      g_variant_builder_add (&rec, "{sv}", "flags", g_variant_new_uint32 (LUMA_SYNC_RECORD_QUEUED | LUMA_SYNC_RECORD_MINE));
      g_variant_builder_add (&r, "{sv}", "name", g_variant_new_string (name));
      g_variant_builder_add (&r, "{sv}", "outcome", g_variant_new_string ("queued"));
      g_variant_builder_add (&r, "{sv}", "record", g_variant_builder_end (&rec));
      g_variant_builder_add_value (&out, g_variant_builder_end (&r));
      g_dbus_method_invocation_return_value (inv, g_variant_new ("(aa{sv})", &out));
    }
  else
    g_dbus_method_invocation_return_dbus_error (inv, "org.projectluma.portal.Sync.Error.Quota", "record_bytes: full");
}

static GVariant *
fake_property (GDBusConnection *c G_GNUC_UNUSED, const char *sender G_GNUC_UNUSED, const char *path G_GNUC_UNUSED,
               const char *iface G_GNUC_UNUSED, const char *prop G_GNUC_UNUSED, GError **error G_GNUC_UNUSED,
               gpointer data G_GNUC_UNUSED)
{
  return g_variant_new_uint32 (1);
}

static const GDBusInterfaceVTable fake_vtable = { fake_call, fake_property, NULL, { 0 } };

static gpointer
fake_thread (gpointer data)
{
  FakePortal *fake = data;
  g_autoptr(GDBusNodeInfo) node = g_dbus_node_info_new_for_xml (portal_xml, NULL);

  g_main_context_push_thread_default (fake->context);
  fake->connection = g_dbus_connection_new_for_address_sync (fake->address,
                                                             G_DBUS_CONNECTION_FLAGS_AUTHENTICATION_CLIENT
                                                             | G_DBUS_CONNECTION_FLAGS_MESSAGE_BUS_CONNECTION,
                                                             NULL, NULL, NULL);
  g_dbus_connection_register_object (fake->connection, "/org/freedesktop/portal/desktop", node->interfaces[0], &fake_vtable,
                                     NULL, NULL, NULL);
  g_bus_own_name_on_connection (fake->connection, "org.freedesktop.portal.Desktop", G_BUS_NAME_OWNER_FLAGS_NONE, NULL, NULL,
                                NULL, NULL);
  g_main_loop_run (fake->loop);
  g_main_context_pop_thread_default (fake->context);
  return NULL;
}

static void
wait_for_name (void)
{
  g_autoptr(GDBusConnection) bus = g_bus_get_sync (G_BUS_TYPE_SESSION, NULL, NULL);

  for (int i = 0; i < 200; i++)
    {
      g_autoptr(GVariant) has = g_dbus_connection_call_sync (bus, "org.freedesktop.DBus", "/org/freedesktop/DBus",
                                                             "org.freedesktop.DBus", "NameHasOwner",
                                                             g_variant_new ("(s)", "org.freedesktop.portal.Desktop"),
                                                             G_VARIANT_TYPE ("(b)"), 0, -1, NULL, NULL);
      gboolean owned = FALSE;
      if (has)
        g_variant_get (has, "(b)", &owned);
      if (owned)
        return;
      g_usleep (10000);
    }
  g_assert_not_reached ();
}

static int changed_count, siblings_count, reset_count;

static void on_changed (LumaSyncStore *s G_GNUC_UNUSED, gpointer d G_GNUC_UNUSED) { changed_count++; }
static void on_reset (LumaSyncStore *s G_GNUC_UNUSED, gpointer d G_GNUC_UNUSED) { reset_count++; }
static void on_siblings (LumaSyncStore *s G_GNUC_UNUSED, const char *r, gpointer d G_GNUC_UNUSED) { if (g_str_equal (r, "slot1")) siblings_count++; }

static void
portal_up (FakePortal *fake, GTestDBus *bus)
{
  g_unsetenv ("LUMA_SYNC_LOCAL_ONLY");
  g_test_dbus_up (bus);
  fake->address = g_strdup (g_test_dbus_get_bus_address (bus));
  fake->context = g_main_context_new ();
  fake->loop = g_main_loop_new (fake->context, FALSE);
  fake->thread = g_thread_new ("fake-portal", fake_thread, fake);
  wait_for_name ();
}

static void
portal_down (FakePortal *fake, GTestDBus *bus)
{
  g_main_loop_quit (fake->loop);
  g_thread_join (fake->thread);
  g_clear_object (&fake->connection);
  g_main_loop_unref (fake->loop);
  g_main_context_unref (fake->context);
  g_free (fake->address);
  g_test_dbus_down (bus);
  g_setenv ("LUMA_SYNC_LOCAL_ONLY", "1", TRUE);
}

static void
test_portal (void)
{
  g_autoptr(GTestDBus) bus = g_test_dbus_new (G_TEST_DBUS_NONE);
  FakePortal fake = { 0 };
  g_autoptr(GError) error = NULL;
  g_autoptr(LumaSyncStore) store = NULL, other = NULL;
  g_autoptr(LumaSyncWriteResult) result = NULL;
  g_autoptr(GBytes) value = b ("v");

  portal_up (&fake, bus);
  store = luma_sync_store_new ("saves", &error);
  other = luma_sync_store_new ("telemetry", &error);
  g_signal_connect (store, "changed", G_CALLBACK (on_changed), NULL);
  g_signal_connect (store, "changed::reset", G_CALLBACK (on_reset), NULL);
  g_signal_connect (store, "siblings", G_CALLBACK (on_siblings), NULL);

  g_assert_cmpint (luma_sync_store_refresh_status_sync (store, NULL, &error), ==, LUMA_SYNC_STATUS_AVAILABLE);
  g_assert_false (luma_sync_store_get_local_only (store));
  g_assert_cmpint (luma_sync_store_get_status (store), ==, LUMA_SYNC_STATUS_AVAILABLE);
  g_assert_cmpint (luma_sync_store_refresh_status_sync (other, NULL, &error), ==, LUMA_SYNC_STATUS_NOT_APPROVED);

  result = luma_sync_store_put_sync (store, "slot1", value, NULL, LUMA_SYNC_CONFLICT_KEEP_BOTH, NULL, &error);
  g_assert_no_error (error);
  g_assert_cmpint (luma_sync_write_result_get_outcome (result), ==, LUMA_SYNC_OUTCOME_QUEUED);
  g_assert_true (luma_sync_record_get_flags (luma_sync_write_result_get_record (result)) & LUMA_SYNC_RECORD_QUEUED);

  g_assert_null (luma_sync_store_remove_sync (store, "slot1", NULL, NULL, &error));
  g_assert_error (error, LUMA_SYNC_ERROR, LUMA_SYNC_ERROR_QUOTA);
  g_clear_error (&error);

  /* Signals: ours (with siblings) arrive; another zone's don't. */
  {
    const char *sibs[] = { "slot1", NULL };
    g_auto(GVariantBuilder) d = G_VARIANT_BUILDER_INIT (G_VARIANT_TYPE_VARDICT);
    GDBusConnection *client = NULL;
    g_variant_builder_add (&d, "{sv}", "siblings", g_variant_new_strv (sibs, -1));
    client = g_bus_get_sync (G_BUS_TYPE_SESSION, NULL, NULL);
    g_dbus_connection_emit_signal (fake.connection, g_dbus_connection_get_unique_name (client),
                                   "/org/freedesktop/portal/desktop", "org.projectluma.portal.Sync", "Changed",
                                   g_variant_new ("(s@a{sv})", "saves", g_variant_builder_end (&d)), NULL);
    g_dbus_connection_emit_signal (fake.connection, g_dbus_connection_get_unique_name (client),
                                   "/org/freedesktop/portal/desktop", "org.projectluma.portal.Sync", "Changed",
                                   g_variant_new ("(s@a{sv})", "library", g_variant_new ("a{sv}", NULL)), NULL);
    for (int i = 0; i < 200 && changed_count < 1; i++)
      {
        g_main_context_iteration (NULL, FALSE);
        g_usleep (5000);
      }
    for (int i = 0; i < 20; i++)
      g_main_context_iteration (NULL, FALSE);
    g_assert_cmpint (changed_count, ==, 1);
    g_assert_cmpint (siblings_count, ==, 1);
    g_assert_cmpint (reset_count, ==, 0);

    /* A reset is a detail of the same signal. */
    g_variant_builder_init (&d, G_VARIANT_TYPE_VARDICT);
    g_variant_builder_add (&d, "{sv}", "reset", g_variant_new_boolean (TRUE));
    g_dbus_connection_emit_signal (fake.connection, g_dbus_connection_get_unique_name (client),
                                   "/org/freedesktop/portal/desktop", "org.projectluma.portal.Sync", "Changed",
                                   g_variant_new ("(s@a{sv})", "saves", g_variant_builder_end (&d)), NULL);
    g_object_unref (client);
    for (int i = 0; i < 200 && reset_count < 1; i++)
      {
        g_main_context_iteration (NULL, FALSE);
        g_usleep (5000);
      }
    g_assert_cmpint (reset_count, ==, 1);
    g_assert_cmpint (changed_count, ==, 2);
  }

  g_clear_object (&store);
  g_clear_object (&other);
  portal_down (&fake, bus);
}

/* Another account is refused what was made for the one before, until the app fetched the zone or asked itself. */
static gboolean
put_is_refused (LumaSyncStore *store)
{
  g_autoptr(GError) error = NULL;
  g_autoptr(GBytes) value = b ("v");
  g_autoptr(LumaSyncWriteResult) result = luma_sync_store_put_sync (store, "slot1", value, NULL, LUMA_SYNC_CONFLICT_KEEP_BOTH,
                                                                    NULL, &error);
  if (result != NULL)
    return FALSE;
  g_assert_error (error, LUMA_SYNC_ERROR, LUMA_SYNC_ERROR_ACCOUNT_CHANGED);
  return TRUE;
}

static gboolean
forget_is_refused (LumaSyncStore *store)
{
  g_autoptr(GError) error = NULL;
  if (luma_sync_store_delete_zone (store, NULL, &error))
    return FALSE;
  g_assert_error (error, LUMA_SYNC_ERROR, LUMA_SYNC_ERROR_ACCOUNT_CHANGED);
  return TRUE;
}

/* One page from *token on; whether it says to start over. */
static gboolean
page (LumaSyncStore *store, char **token, gboolean *more)
{
  g_autoptr(GError) error = NULL;
  g_autoptr(LumaSyncChanges) changes = luma_sync_store_fetch_changes (store, *token, NULL, &error);

  g_assert_no_error (error);
  g_set_str (token, luma_sync_changes_get_token (changes));
  *more = luma_sync_changes_get_more (changes);
  return luma_sync_changes_get_reset (changes);
}

/* Pages from *token on to the end; how often it was told to start over. */
static int
pages (LumaSyncStore *store, char **token)
{
  gboolean more = TRUE;
  int resets = 0;

  for (int i = 0; more; i++)
    {
      g_assert_cmpint (i, <, 20);
      resets += page (store, token, &more);
    }
  return resets;
}

static gboolean
list_is_refused (LumaSyncStore *store, const char *after)
{
  g_autoptr(GError) error = NULL;
  g_autoptr(GPtrArray) records = luma_sync_store_list (store, after, 0, NULL, &error);

  if (records != NULL)
    return FALSE;
  g_assert_error (error, LUMA_SYNC_ERROR, LUMA_SYNC_ERROR_ACCOUNT_CHANGED);
  return TRUE;
}

static void on_account (LumaSyncStore *s G_GNUC_UNUSED, GParamSpec *p G_GNUC_UNUSED, gpointer count) { (*(int *) count)++; }
static void on_done (GObject *s G_GNUC_UNUSED, GAsyncResult *r, gpointer out) { *(GAsyncResult **) out = g_object_ref (r); }

static void
test_accounts (void)
{
  g_autoptr(GTestDBus) bus = g_test_dbus_new (G_TEST_DBUS_NONE);
  FakePortal fake = { 0 };
  g_autoptr(GError) error = NULL;
  g_autoptr(LumaSyncStore) store = NULL, other = NULL;
  g_autoptr(GAsyncResult) done = NULL;
  g_autofree char *token = NULL, *shown = NULL;
  gboolean more = FALSE;
  int notified = 0;

  account = "a";
  portal_up (&fake, bus);
  store = luma_sync_store_new ("saves", NULL);
  other = luma_sync_store_new ("library", NULL);
  g_signal_connect (store, "notify::account", G_CALLBACK (on_account), &notified);
  g_assert_null (luma_sync_store_get_account (store));
  g_assert_false (put_is_refused (store));
  g_assert_false (forget_is_refused (other));
  g_assert_cmpint (writes[0], ==, 2);

  /* What the library asks and what is shown moves nothing. */
  account = "b";
  g_assert_true (put_is_refused (store));
  luma_sync_store_subscribe (store, NULL, on_done, &done);
  while (done == NULL)
    g_main_context_iteration (NULL, TRUE);
  g_assert_true (luma_sync_store_subscribe_finish (store, done, NULL));
  while (notified == 0)
    g_main_context_iteration (NULL, TRUE);
  g_object_get (store, "account", &shown, NULL);
  g_assert_cmpstr (shown, ==, "b");
  g_assert_true (put_is_refused (store));
  g_assert_true (forget_is_refused (store));
  g_assert_null (luma_sync_store_get (store, "slot1", NULL, &error));
  g_assert_error (error, LUMA_SYNC_ERROR, LUMA_SYNC_ERROR_ACCOUNT_CHANGED);
  g_clear_error (&error);

  /* A fetch from the start to the end does, for its zone; first the app hears that it has to start over. */
  g_assert_true (page (store, &token, &more));
  g_assert_false (page (store, &token, &more));
  g_assert_true (more);
  g_assert_true (put_is_refused (store));
  account = "a";
  g_assert_true (put_is_refused (store));
  g_assert_true (page (store, &token, &more));
  account = "b";
  g_assert_cmpint (pages (store, &token), ==, 0);
  g_assert_cmpint (writes[1], ==, 0);
  g_assert_false (put_is_refused (store));
  g_assert_false (forget_is_refused (store));
  g_assert_true (forget_is_refused (other));
  g_assert_false (forget_is_refused (store));
  g_assert_cmpint (writes[1], ==, 3);

  /* So does asking, for every zone, once the app has the answer. */
  g_clear_object (&done);
  luma_sync_store_refresh_status (store, NULL, on_done, &done);
  while (done == NULL)
    g_main_context_iteration (NULL, TRUE);
  g_assert_true (put_is_refused (other));
  luma_sync_store_refresh_status_finish (store, done, NULL);
  g_assert_false (put_is_refused (other));
  account = "a";
  g_assert_true (page (store, &token, &more));
  g_assert_true (put_is_refused (store));
  luma_sync_store_refresh_status_sync (store, NULL, NULL);
  g_assert_false (put_is_refused (store));
  g_assert_cmpint (writes[0], ==, 3);

  account = NULL;
  g_clear_object (&done);
  g_clear_object (&store);
  g_clear_object (&other);
  portal_down (&fake, bus);
}

/* Two fetch loops, each with its own token, and a list: all get to the end, and then the zone is the new account's. */
static void
test_accounts_loops (void)
{
  g_autoptr(GTestDBus) bus = g_test_dbus_new (G_TEST_DBUS_NONE);
  FakePortal fake = { 0 };
  g_autoptr(LumaSyncStore) store = NULL;
  char *tokens[2] = { NULL, NULL };
  gboolean more[2] = { TRUE, TRUE };

  account = "a";
  portal_up (&fake, bus);
  store = luma_sync_store_new ("saves", NULL);
  pages (store, &tokens[0]);
  pages (store, &tokens[1]);
  account = "b";
  for (int i = 0; more[0] || more[1]; i++)
    {
      g_assert_cmpint (i, <, 20);
      if (more[i % 2])
        page (store, &tokens[i % 2], &more[i % 2]);
    }
  g_assert_false (put_is_refused (store));

  account = "a";
  g_assert_true (list_is_refused (store, NULL));
  g_assert_false (list_is_refused (store, NULL));
  g_assert_true (put_is_refused (store));
  g_assert_false (list_is_refused (store, "half"));
  g_assert_false (put_is_refused (store));

  account = NULL;
  g_free (tokens[0]);
  g_free (tokens[1]);
  g_clear_object (&store);
  portal_down (&fake, bus);
}

/* An app with a copy for each account. From here to the end mark it is the guide's example (connect-sync.md). */
typedef struct { char *account, *token; int applied, unsent; } Copy;
typedef struct { LumaSyncStore *store; Copy *copy; Copy copies[2]; } Game;

static Copy *
game_copy_for (Game *game, const char *now)
{
  Copy *copy = &game->copies[now[0] == 'b'];
  g_set_str (&copy->account, now);
  return copy;
}

static void game_apply (Game *game, GPtrArray *records) { game->copy->applied += records->len == 0; }

static void
game_send_unsent (Game *game)
{
  while (game->copy->unsent && !put_is_refused (game->store))
    game->copy->unsent--;
}

/* [guide] */
/* Takes the copy of the account signed in now; the last one's stays in its file. */
static void
game_open (Game *game)
{
  g_autofree char *now = NULL;

  luma_sync_store_refresh_status_sync (game->store, NULL, NULL);
  now = luma_sync_store_get_account (game->store);      /* NULL: no portal, or an older Luma */
  if (now != NULL && g_strcmp0 (now, game->copy->account) != 0)
    game->copy = game_copy_for (game, now);
}

static void
game_fetch (Game *game)
{
  gboolean more = TRUE;

  game_open (game);
  while (more)
    {
      g_autoptr(LumaSyncChanges) changes = luma_sync_store_fetch_changes (game->store, game->copy->token, NULL, NULL);

      if (changes == NULL)
        return;
      if (luma_sync_changes_get_reset (changes))
        {
          game_open (game);
          g_clear_pointer (&game->copy->token, g_free);
          continue;
        }
      game_apply (game, luma_sync_changes_get_records (changes));
      g_set_str (&game->copy->token, luma_sync_changes_get_token (changes));    /* and save the copy */
      more = luma_sync_changes_get_more (changes);
    }
  game_send_unsent (game);
}
/* [/guide] */

static void
test_accounts_guide (void)
{
  g_autoptr(GTestDBus) bus = g_test_dbus_new (G_TEST_DBUS_NONE);
  FakePortal fake = { 0 };
  Game game = { .copy = &game.copies[0] };

  account = "a";
  writes[0] = writes[1] = 0;
  portal_up (&fake, bus);
  game.store = luma_sync_store_new ("saves", NULL);
  game_fetch (&game);
  account = "b";
  game.copy->unsent = 1;        /* made under a, and too late for it */
  g_assert_true (put_is_refused (game.store));
  game_fetch (&game);
  g_assert_true (game.copy == &game.copies[1]);
  g_assert_cmpint (writes[0] + writes[1], ==, 0);
  account = "a";
  game_fetch (&game);
  g_assert_true (game.copy == &game.copies[0]);
  g_assert_cmpint (game.copy->unsent, ==, 0);
  g_assert_cmpint (writes[0], ==, 1);
  g_assert_cmpint (writes[1], ==, 0);

  for (int i = 0; i < 2; i++)
    {
      g_free (game.copies[i].account);
      g_free (game.copies[i].token);
    }
  account = NULL;
  g_clear_object (&game.store);
  portal_down (&fake, bus);
}

/* What the app asked for while it held a's data stays a's, however long it waits for one of the pool's threads. */
static void
test_accounts_queued (void)
{
  g_autoptr(GTestDBus) bus = g_test_dbus_new (G_TEST_DBUS_NONE);
  FakePortal fake = { 0 };
  g_autoptr(LumaSyncStore) store = NULL;
  g_autoptr(GCancellable) cancel = g_cancellable_new ();
  g_autoptr(GBytes) value = b ("a's value");
  g_autoptr(GError) error = NULL;
  g_autofree char *token = NULL;
  GAsyncResult *slow[10] = { NULL }, *put = NULL, *opened = NULL;

  account = "a";
  writes[0] = writes[1] = 0;
  portal_up (&fake, bus);
  store = luma_sync_store_new ("saves", NULL);
  g_assert_false (put_is_refused (store));
  for (guint i = 0; i < G_N_ELEMENTS (slow); i++)
    luma_sync_store_put (store, "slow", value, NULL, LUMA_SYNC_CONFLICT_KEEP_BOTH, cancel, on_done, &slow[i]);
  while (g_atomic_int_get (&slow_count) < (int) G_N_ELEMENTS (slow))
    g_usleep (1000);
  luma_sync_store_put (store, "slot1", value, NULL, LUMA_SYNC_CONFLICT_KEEP_BOTH, NULL, on_done, &put);
  luma_sync_store_open_asset (store, "slot1", "f", NULL, NULL, on_done, &opened);

  account = "b";
  pages (store, &token);
  while (put == NULL || opened == NULL)
    g_main_context_iteration (NULL, TRUE);
  g_assert_null (luma_sync_store_put_finish (store, put, &error));
  g_assert_error (error, LUMA_SYNC_ERROR, LUMA_SYNC_ERROR_ACCOUNT_CHANGED);
  g_clear_error (&error);
  g_assert_null (luma_sync_store_open_asset_finish (store, opened, &error));
  g_assert_error (error, LUMA_SYNC_ERROR, LUMA_SYNC_ERROR_ACCOUNT_CHANGED);
  g_assert_cmpint (writes[1], ==, 0);
  g_assert_false (put_is_refused (store));

  g_cancellable_cancel (cancel);
  for (guint i = 0; i < G_N_ELEMENTS (slow); i++)
    {
      while (slow[i] == NULL)
        g_main_context_iteration (NULL, TRUE);
      g_object_unref (slow[i]);
    }
  g_object_unref (put);
  g_object_unref (opened);
  account = NULL;
  g_clear_object (&store);
  portal_down (&fake, bus);
}

int
main (int argc, char **argv)
{
  g_autofree char *home = g_dir_make_tmp ("luma-sync-test-XXXXXX", NULL);

  g_setenv ("XDG_DATA_HOME", home, TRUE);
  g_setenv ("LUMA_SYNC_LOCAL_ONLY", "1", TRUE);
  g_test_init (&argc, &argv, NULL);
  g_test_add_func ("/sync/bad-label", test_bad_label);
  g_test_add_func ("/sync/local/records", test_local_records);
  g_test_add_func ("/sync/local/changes-and-limits", test_local_changes_and_limits);
  g_test_add_func ("/sync/local/unseen", test_local_unseen);
  g_test_add_func ("/sync/local/assets-and-leases", test_local_assets_and_leases);
  g_test_add_func ("/sync/local/async", test_local_async);
  g_test_add_func ("/sync/portal", test_portal);
  g_test_add_func ("/sync/accounts", test_accounts);
  g_test_add_func ("/sync/accounts-loops", test_accounts_loops);
  g_test_add_func ("/sync/accounts-guide", test_accounts_guide);
  g_test_add_func ("/sync/accounts-queued", test_accounts_queued);
  return g_test_run ();
}
