/* SPDX-License-Identifier: Apache-2.0 */
/* Which Luma account's data the app holds, zone by zone, so that after a switch its writes don't reach another one's.
 *
 * It moves on only when the app asks for the status (every zone), or has read the zone from the start to the end. What
 * the library asks or hears by itself moves nothing. An account is LumaSyncStore:account's value; NULL is an older Luma,
 * which is never sent a name. One state for the process: the service knows the app's copies by their connection. */
#include "luma-sync-private.h"

/* No account's value: the app holds data of two, or of nobody knows whom, so the service refuses its calls. */
#define MIXED "-"

typedef struct
{
  gboolean known;
  char *account;                /* whose data it is, once known */
  GHashTable *next;             /* reads from the start that aren't at the end yet go on at these, or NULL; */
  char *of;                     /* they are of this account */
} Zone;

GRWLock luma_sync_naming;
char *luma_sync_named;

static GMutex lock;
static GDBusConnection *on;     /* a weak pointer */
static gboolean asked, seen;    /* seen: by the app, not only by the library before the app's first call */
static char *first, *all;       /* what the library was told first; for every zone that isn't known by itself */
static GHashTable *zones;

static void
zone_end (Zone *zone)
{
  g_clear_pointer (&zone->next, g_hash_table_unref);
  g_clear_pointer (&zone->of, g_free);
}

static void
zone_free (gpointer data)
{
  Zone *zone = data;
  zone_end (zone);
  g_free (zone->account);
  g_free (zone);
}

static void
zone_set (Zone *zone, const char *account)
{
  zone->known = TRUE;
  g_set_str (&zone->account, account);
}

static Zone *
zone_for (const char *label)
{
  Zone *zone = zones ? g_hash_table_lookup (zones, label) : NULL;

  if (zones == NULL)
    zones = g_hash_table_new_full (g_str_hash, g_str_equal, g_free, zone_free);
  if (zone == NULL)
    {
      zone = g_new0 (Zone, 1);
      g_hash_table_insert (zones, g_strdup (label), zone);
    }
  return zone;
}

/* Calls go over @connection from now on; nothing is known of a new one. */
void
luma_sync_held_use (GDBusConnection *connection)
{
  g_autoptr(GMutexLocker) locker = g_mutex_locker_new (&lock);

  if (!g_set_weak_pointer (&on, connection))
    return;
  asked = seen = FALSE;
  g_clear_pointer (&first, g_free);
  g_clear_pointer (&all, g_free);
  g_clear_pointer (&zones, g_hash_table_unref);
  g_rw_lock_writer_lock (&luma_sync_naming);
  g_clear_pointer (&luma_sync_named, g_free);
  g_rw_lock_writer_unlock (&luma_sync_naming);
}

/* Whose data the app holds; for @reading one record while the app starts over, the account's it starts over with.
 * FALSE: the library has to ask first. */
gboolean
luma_sync_held_of (const char *label, gboolean reading, char **account)
{
  g_autoptr(GMutexLocker) locker = g_mutex_locker_new (&lock);
  Zone *zone = zone_for (label);
  const char *held = zone->known ? zone->account : all;

  *account = g_strdup (reading && zone->next && g_strcmp0 (held, MIXED) == 0 ? zone->of : held);
  return zone->known || asked;
}

/* For a call made before the library had asked: the account it was told first. */
gboolean
luma_sync_held_first (char **account)
{
  g_autoptr(GMutexLocker) locker = g_mutex_locker_new (&lock);
  *account = g_strdup (first);
  return asked;
}

/* Whose data the app means by going on at @from ("": the start). FALSE: whoever's is signed in. */
gboolean
luma_sync_held_at (const char *label, const char *from, char **account)
{
  g_autoptr(GMutexLocker) locker = g_mutex_locker_new (&lock);
  Zone *zone = zone_for (label);
  const char *held = zone->known ? zone->account : all;

  if (zone->next && g_hash_table_contains (zone->next, from))
    {
      *account = g_strdup (zone->of);
      return TRUE;
    }
  if (*from == '\0' && g_strcmp0 (held, MIXED) == 0)
    return FALSE;
  *account = g_strdup (held);
  return zone->known || asked;
}

/* The status was asked for; @by_app: the app has the answer now. */
void
luma_sync_held_asked (const char *account, gboolean by_app)
{
  g_autoptr(GMutexLocker) locker = g_mutex_locker_new (&lock);
  GHashTableIter iter;
  gpointer zone;

  if (!asked)
    g_set_str (&first, account);
  if (!asked || by_app)
    g_set_str (&all, account);
  asked = TRUE;
  seen = seen || by_app;
  if (!by_app || zones == NULL)
    return;
  g_hash_table_iter_init (&iter, zones);
  while (g_hash_table_iter_next (&iter, NULL, &zone))
    ((Zone *) zone)->known = FALSE;
}

/* The app is about to get a part of @account's data, read from @from; it goes on at @next, "" at the end. */
void
luma_sync_held_read (const char *label, const char *from, const char *account, const char *next)
{
  g_autoptr(GMutexLocker) locker = g_mutex_locker_new (&lock);
  Zone *zone = zone_for (label);

  if (zone->next && g_strcmp0 (zone->of, account) != 0)
    zone_end (zone);
  if (*from != '\0' && !(zone->next && g_hash_table_contains (zone->next, from)))
    return;
  if (*next == '\0')
    {
      zone_end (zone);
      zone_set (zone, account);
      return;
    }
  if (g_strcmp0 (zone->known ? zone->account : all, account) != 0)
    zone_set (zone, account ? MIXED : NULL);
  if (zone->next == NULL)
    zone->next = g_hash_table_new_full (g_str_hash, g_str_equal, g_free, NULL);
  g_hash_table_add (zone->next, g_strdup (next));
  g_set_str (&zone->of, account);
}

/* The app is about to hear that it has to start over. @refused: what it holds is of another account than is signed in;
 * else a token from an earlier run of an app that never looked at the account: nobody knows whose data it has. */
void
luma_sync_held_starts_over (const char *label, const char *account, gboolean refused)
{
  g_autoptr(GMutexLocker) locker = g_mutex_locker_new (&lock);
  Zone *zone = zone_for (label);

  if (account != NULL && (refused || (!seen && !zone->known)))
    zone_set (zone, MIXED);
  if (refused && g_strcmp0 (zone->of, account) == 0)
    zone_end (zone);
}
