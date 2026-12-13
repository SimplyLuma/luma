/* SPDX-License-Identifier: Apache-2.0 */
/* Which Luma account's data the app holds, zone by zone, so that after a switch its writes don't reach another one's.
 *
 * It moves on only when the app asks for the status (every zone), or has fetched the zone from the start to the end.
 * What the library asks or hears by itself moves nothing. An account is LumaSyncStore:account's value; NULL is an older
 * Luma, which is never sent a name. One state for each bus connection: the service knows the app's copies by it. */
#include "luma-sync-private.h"

/* No account's value: the app holds data of two, or of nobody knows whom, so the service refuses its writes. */
#define MIXED "-"

typedef struct
{
  gboolean known;
  char *account;                /* whose data it is, once known */
  char *next;                   /* a fetch from the start goes on with this token, */
  char *of;                     /* and is of this account */
} Zone;

struct _LumaSyncHeld
{
  GMutex lock;
  Zone all;                     /* for every zone that isn't known by itself */
  gboolean seen;                /* the app saw it, not only the library before the app's first call */
  char *now;                    /* the account the service was told last; NULL after a question for the status */
  GHashTable *zones;
};

static void
zone_free (gpointer data)
{
  Zone *zone = data;
  g_free (zone->account);
  g_free (zone->next);
  g_free (zone->of);
  g_free (zone);
}

static void
zone_set (Zone *zone, gboolean known, const char *account)
{
  zone->known = known;
  g_set_str (&zone->account, account);
}

static void
held_free (gpointer data)
{
  LumaSyncHeld *held = data;
  g_mutex_clear (&held->lock);
  g_free (held->all.account);
  g_free (held->now);
  g_hash_table_unref (held->zones);
  g_free (held);
}

LumaSyncHeld *
luma_sync_held_for (GDBusConnection *connection)
{
  static GMutex lock;
  g_autoptr(GMutexLocker) locker = g_mutex_locker_new (&lock);
  LumaSyncHeld *held = g_object_get_data (G_OBJECT (connection), "luma-sync-held");

  if (held == NULL)
    {
      held = g_new0 (LumaSyncHeld, 1);
      g_mutex_init (&held->lock);
      held->zones = g_hash_table_new_full (g_str_hash, g_str_equal, g_free, zone_free);
      g_object_set_data_full (G_OBJECT (connection), "luma-sync-held", held, held_free);
    }
  return held;
}

static Zone *
zone_for (LumaSyncHeld *held, const char *label)
{
  Zone *zone = g_hash_table_lookup (held->zones, label);

  if (zone == NULL)
    {
      zone = g_new0 (Zone, 1);
      g_hash_table_insert (held->zones, g_strdup (label), zone);
    }
  return zone;
}

/* Whose changes the app means by @token (NULL: whose data it holds). FALSE: the library has to ask first. */
gboolean
luma_sync_held_get (LumaSyncHeld *held, const char *label, const char *token, char **account)
{
  g_autoptr(GMutexLocker) locker = g_mutex_locker_new (&held->lock);
  Zone *zone = zone_for (held, label);

  if (token != NULL && zone->next != NULL && g_str_equal (token, zone->next))
    {
      *account = g_strdup (zone->of);
      return TRUE;
    }
  if (!zone->known)
    zone = &held->all;
  *account = g_strdup (zone->account);
  return zone->known;
}

/* The status was asked for; @seen: by the app, which has it now. */
void
luma_sync_held_asked (LumaSyncHeld *held, const char *account, gboolean seen)
{
  g_autoptr(GMutexLocker) locker = g_mutex_locker_new (&held->lock);
  GHashTableIter iter;
  gpointer zone;

  if (!seen && held->all.known)
    return;
  zone_set (&held->all, TRUE, account);
  held->seen = held->seen || seen;
  g_hash_table_iter_init (&iter, held->zones);
  while (seen && g_hash_table_iter_next (&iter, NULL, &zone))
    zone_set (zone, FALSE, NULL);
}

/* The app is about to get changes of @account, fetched from @token. */
void
luma_sync_held_fetched (LumaSyncHeld *held, const char *label, const char *token, const char *account, const char *next,
                        gboolean more)
{
  g_autoptr(GMutexLocker) locker = g_mutex_locker_new (&held->lock);
  Zone *zone = zone_for (held, label);
  const Zone *now = zone->known ? zone : &held->all;
  const char *mixed = account ? MIXED : NULL;
  gboolean whole = *token == '\0' || (zone->next && g_str_equal (token, zone->next) && g_strcmp0 (account, zone->of) == 0);

  if (whole)
    g_clear_pointer (&zone->next, g_free);
  if (more && *next == '\0')
    {
      /* A token from an earlier run of an app that never looked at the account: nobody knows whose data it has. */
      if (!held->seen && !zone->known)
        zone_set (zone, TRUE, mixed);
    }
  else if (whole && more)
    {
      if (g_strcmp0 (now->account, account) != 0)
        zone_set (zone, TRUE, mixed);
      g_set_str (&zone->next, next);
      g_set_str (&zone->of, account);
    }
  else if (whole)
    zone_set (zone, TRUE, account);
}

gboolean
luma_sync_held_is_mixed (const char *account)
{
  return g_strcmp0 (account, MIXED) == 0;
}

void
luma_sync_held_set_now (LumaSyncHeld *held, const char *account)
{
  g_autoptr(GMutexLocker) locker = g_mutex_locker_new (&held->lock);
  g_set_str (&held->now, account);
}

gboolean
luma_sync_held_is_now (LumaSyncHeld *held, const char *account)
{
  g_autoptr(GMutexLocker) locker = g_mutex_locker_new (&held->lock);
  return g_strcmp0 (held->now, account) == 0;
}
