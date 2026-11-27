/* SPDX-License-Identifier: GPL-3.0-or-later
 * SPDX-FileCopyrightText: 2026 Project Luma contributors
 */
#define G_LOG_DOMAIN "LumaCastMiracast"

#include "lc-backend.h"

#include <net/if.h>
#include <string.h>
#include <avahi-gobject/ga-client.h>
#include <gst/gst.h>
#include <NetworkManager.h>

#include "nd-dummy-wfd-sink.h"
#include "nd-wfd-mice-provider.h"
#include "nd-wfd-mice-sink.h"
#include "nd-wfd-p2p-provider.h"
#include "nd-wfd-p2p-sink.h"
#include "wfd/wfd-media-factory.h"

#include "lc-info.h"
#include "lc-secret-agent.h"

typedef struct
{
  gchar          *id;
  LcEndpointKind  kind;
  NdSink         *sink;
  GVariant       *info;      /* NULL while the peer is not a display sink */
  gboolean        announced; /* EndpointAdded was emitted */
  gint64          last_changed;
} LcEndpoint;

typedef struct
{
  NMDevice         *device;
  NdWFDP2PProvider *provider;
} LcP2PDevice;

struct _LcBackend
{
  GObject             parent_instance;

  NMClient           *nm_client;
  gboolean            nm_ready;
  gboolean            nm_failed;
  GCancellable       *cancellable;
  GPtrArray          *p2p_devices;   /* LcP2PDevice */
  LcSecretAgent      *agent;

  GaClient           *avahi_client;
  NdWFDMiceProvider  *mice_provider;
  gboolean            avahi_running;
  gboolean            mice_browsing;

  GHashTable         *endpoints;     /* id -> LcEndpoint */
  GPtrArray          *sessions;

  gboolean            discovering;
  gboolean            wifi_direct;
  gboolean            active;

  gboolean            available;
  const gchar        *unavailable_reason;
  gboolean            static_endpoints;
};

G_DEFINE_TYPE (LcBackend, lc_backend, G_TYPE_OBJECT)

enum {
  SIGNAL_ENDPOINT_ADDED,
  SIGNAL_ENDPOINT_CHANGED,
  SIGNAL_ENDPOINT_REMOVED,
  SIGNAL_AVAILABILITY_CHANGED,
  SIGNAL_DISCOVERING_CHANGED,
  SIGNAL_SESSION_ENDED,
  N_SIGNALS
};

static guint signals[N_SIGNALS];

static void update_availability (LcBackend *self);
static void refresh_endpoint (LcBackend *self, LcEndpoint *ep);

static void
lc_endpoint_free (LcEndpoint *ep)
{
  if (ep->sink && ep->kind == LC_ENDPOINT_P2P)
    {
      NMWifiP2PPeer *peer = nd_wfd_p2p_sink_get_peer (ND_WFD_P2P_SINK (ep->sink));
      if (peer)
        g_signal_handlers_disconnect_matched (peer, G_SIGNAL_MATCH_DATA, 0, 0, NULL, NULL, ep);
    }
  if (ep->sink)
    g_signal_handlers_disconnect_matched (ep->sink, G_SIGNAL_MATCH_DATA, 0, 0, NULL, NULL, ep);
  g_free (ep->id);
  g_clear_object (&ep->sink);
  g_clear_pointer (&ep->info, g_variant_unref);
  g_free (ep);
}

static gboolean
p2p_usable (LcBackend *self, const gchar **reason)
{
  gboolean have_device = FALSE;
  const GPtrArray *devices;

  if (self->nm_failed)
    {
      *reason = "no-networkmanager";
      return FALSE;
    }
  if (!self->nm_ready || !self->nm_client)
    {
      *reason = "starting";
      return FALSE;
    }
  if (!nm_client_wireless_get_enabled (self->nm_client))
    {
      *reason = "wifi-disabled";
      return FALSE;
    }

  devices = nm_client_get_devices (self->nm_client);
  for (guint i = 0; devices && i < devices->len; i++)
    {
      NMDevice *dev = g_ptr_array_index (devices, i);

      if (NM_IS_DEVICE_WIFI_P2P (dev) && nm_device_get_state (dev) > NM_DEVICE_STATE_UNAVAILABLE)
        have_device = TRUE;
      if (NM_IS_DEVICE_WIFI (dev) && nm_device_get_state (dev) == NM_DEVICE_STATE_ACTIVATED &&
          nm_device_wifi_get_mode (NM_DEVICE_WIFI (dev)) == NM_802_11_MODE_AP)
        {
          *reason = "wifi-direct-busy";
          return FALSE;
        }
    }

  if (!have_device)
    {
      *reason = "no-p2p-device";
      return FALSE;
    }

  *reason = "";
  return TRUE;
}

static gboolean
network_up (LcBackend *self)
{
  const GPtrArray *devices;

  /* Without NetworkManager there is no way to tell; assume a network. */
  if (!self->nm_client || self->nm_failed || !self->nm_ready)
    return TRUE;

  devices = nm_client_get_devices (self->nm_client);
  for (guint i = 0; devices && i < devices->len; i++)
    {
      NMDevice *dev = g_ptr_array_index (devices, i);

      if (NM_IS_DEVICE_WIFI_P2P (dev) || nm_device_get_device_type (dev) == NM_DEVICE_TYPE_LOOPBACK)
        continue;
      if (nm_device_get_state (dev) == NM_DEVICE_STATE_ACTIVATED)
        return TRUE;
    }
  return FALSE;
}

static gboolean
mice_usable (LcBackend *self)
{
  return self->avahi_running && network_up (self);
}

static gboolean
endpoint_visible (LcBackend *self, LcEndpoint *ep)
{
  const gchar *reason;

  if (!ep->info)
    return FALSE;
  switch (ep->kind)
    {
    case LC_ENDPOINT_P2P:
      return self->wifi_direct && p2p_usable (self, &reason);
    case LC_ENDPOINT_MICE:
      return ep->sink && g_object_get_data (G_OBJECT (ep->sink), "luma-static") ? TRUE : mice_usable (self);
    case LC_ENDPOINT_DIRECT:
      return TRUE;
    default:
      return FALSE;
    }
}

static gboolean
info_differs (GVariant *a, GVariant *b)
{
  g_autoptr(GVariantDict) da = NULL;
  g_autoptr(GVariantDict) db = NULL;
  gint32 sa = 0, sb = 0;
  g_autoptr(GVariant) ea = NULL;
  g_autoptr(GVariant) eb = NULL;

  if (!a || !b)
    return a != b;

  /* Ignore small signal strength changes (every scan reports a new value). */
  da = g_variant_dict_new (a);
  db = g_variant_dict_new (b);
  g_variant_dict_lookup (da, "signal", "i", &sa);
  g_variant_dict_lookup (db, "signal", "i", &sb);
  g_variant_dict_remove (da, "signal");
  g_variant_dict_remove (db, "signal");
  ea = g_variant_ref_sink (g_variant_dict_end (da));
  eb = g_variant_ref_sink (g_variant_dict_end (db));

  return !g_variant_equal (ea, eb) || ABS (sa - sb) >= 10;
}

static void
announce (LcBackend *self, LcEndpoint *ep)
{
  gboolean visible = self->discovering && endpoint_visible (self, ep);

  if (visible && !ep->announced)
    {
      g_autofree gchar *printed = g_variant_print (ep->info, FALSE);

      ep->announced = TRUE;
      g_message ("endpoint added %s: %s", ep->id, printed);
      g_signal_emit (self, signals[SIGNAL_ENDPOINT_ADDED], 0, ep->id, ep->info);
    }
  else if (!visible && ep->announced)
    {
      ep->announced = FALSE;
      g_message ("endpoint removed %s", ep->id);
      g_signal_emit (self, signals[SIGNAL_ENDPOINT_REMOVED], 0, ep->id);
    }
}

static void
set_info (LcBackend *self, LcEndpoint *ep, GVariant *info)
{
  g_autoptr(GVariant) owned = info;
  gboolean changed = info_differs (ep->info, info);

  if (!changed)
    {
      /* keep the newest signal value for GetEndpoints */
      g_clear_pointer (&ep->info, g_variant_unref);
      ep->info = g_steal_pointer (&owned);
      announce (self, ep);
      return;
    }

  g_clear_pointer (&ep->info, g_variant_unref);
  ep->info = g_steal_pointer (&owned);

  if (ep->announced && ep->info && self->discovering && endpoint_visible (self, ep))
    {
      g_debug ("endpoint changed %s", ep->id);
      g_signal_emit (self, signals[SIGNAL_ENDPOINT_CHANGED], 0, ep->id, ep->info);
    }
  else
    {
      announce (self, ep);
    }
}

/* P2P ********************************************************************/

static GVariant *
p2p_info_for_sink (LcBackend *self, NdWFDP2PSink *sink)
{
  NMWifiP2PPeer *peer = nd_wfd_p2p_sink_get_peer (sink);
  NMDevice *device = nd_wfd_p2p_sink_get_device (sink);
  GBytes *ies;
  LcP2PPeerInfo info = { 0 };

  if (!peer)
    return NULL;
  ies = nm_wifi_p2p_peer_get_wfd_ies (peer);
  info.name = nm_wifi_p2p_peer_get_name (peer);
  info.hw_address = nm_wifi_p2p_peer_get_hw_address (peer);
  info.manufacturer = nm_wifi_p2p_peer_get_manufacturer (peer);
  info.model = nm_wifi_p2p_peer_get_model (peer);
  info.interface = device ? nm_device_get_iface (device) : NULL;
  info.wfd_ies = ies ? g_bytes_get_data (ies, &info.wfd_ies_length) : NULL;
  info.strength = nm_wifi_p2p_peer_get_strength (peer);
  info.pin_supported = lc_nm_supports_wps_pin ();

  if (!info.hw_address)
    return NULL;

  return lc_endpoint_info_p2p (&info);
}

static void
p2p_peer_notify_cb (LcEndpoint *ep, GParamSpec *pspec, NMWifiP2PPeer *peer)
{
  LcBackend *self = g_object_get_data (G_OBJECT (ep->sink), "luma-backend");

  if (self)
    refresh_endpoint (self, ep);
}

static void
p2p_sink_added_cb (LcBackend *self, NdSink *sink, NdProvider *provider)
{
  NMWifiP2PPeer *peer = nd_wfd_p2p_sink_get_peer (ND_WFD_P2P_SINK (sink));
  g_autofree gchar *id = NULL;
  LcEndpoint *ep;

  if (!peer || !nm_wifi_p2p_peer_get_hw_address (peer))
    return;

  id = lc_endpoint_id_p2p (nm_wifi_p2p_peer_get_hw_address (peer));
  ep = g_hash_table_lookup (self->endpoints, id);
  if (ep)
    {
      /* A new peer object for a known device (NetworkManager restarted) */
      g_signal_handlers_disconnect_matched (ep->sink, G_SIGNAL_MATCH_DATA, 0, 0, NULL, NULL, ep);
      if (nd_wfd_p2p_sink_get_peer (ND_WFD_P2P_SINK (ep->sink)))
        g_signal_handlers_disconnect_matched (nd_wfd_p2p_sink_get_peer (ND_WFD_P2P_SINK (ep->sink)),
                                              G_SIGNAL_MATCH_DATA, 0, 0, NULL, NULL, ep);
      g_set_object (&ep->sink, sink);
    }
  else
    {
      ep = g_new0 (LcEndpoint, 1);
      ep->id = g_strdup (id);
      ep->kind = LC_ENDPOINT_P2P;
      ep->sink = g_object_ref (sink);
      g_hash_table_insert (self->endpoints, ep->id, ep);
    }

  g_object_set_data (G_OBJECT (sink), "luma-backend", self);
  g_signal_connect_swapped (peer, "notify", G_CALLBACK (p2p_peer_notify_cb), ep);
  g_debug ("P2P peer %s (%s) seen", nm_wifi_p2p_peer_get_hw_address (peer), nm_wifi_p2p_peer_get_name (peer));
  refresh_endpoint (self, ep);
}

static gboolean
session_uses_sink (LcBackend *self, NdSink *sink)
{
  for (guint i = 0; i < self->sessions->len; i++)
    if (lc_session_get_sink (g_ptr_array_index (self->sessions, i)) == sink)
      return TRUE;
  return FALSE;
}

static void
remove_endpoint (LcBackend *self, LcEndpoint *ep)
{
  if (ep->announced)
    {
      g_message ("endpoint removed %s", ep->id);
      g_signal_emit (self, signals[SIGNAL_ENDPOINT_REMOVED], 0, ep->id);
    }
  if (ep->kind == LC_ENDPOINT_P2P && ep->sink)
    {
      NMWifiP2PPeer *peer = nd_wfd_p2p_sink_get_peer (ND_WFD_P2P_SINK (ep->sink));
      if (peer)
        g_signal_handlers_disconnect_matched (peer, G_SIGNAL_MATCH_DATA, 0, 0, NULL, NULL, ep);
    }
  g_hash_table_remove (self->endpoints, ep->id);
}

static void
p2p_sink_removed_cb (LcBackend *self, NdSink *sink, NdProvider *provider)
{
  GHashTableIter iter;
  LcEndpoint *ep;

  g_hash_table_iter_init (&iter, self->endpoints);
  while (g_hash_table_iter_next (&iter, NULL, (gpointer *) &ep))
    {
      if (ep->sink != sink)
        continue;
      /* A session keeps its own reference; the endpoint goes away from the list. */
      if (session_uses_sink (self, sink))
        g_debug ("endpoint %s left discovery during a session", ep->id);
      remove_endpoint (self, ep);
      return;
    }
}

static void
p2p_apply_discovery (LcBackend *self)
{
  for (guint i = 0; i < self->p2p_devices->len; i++)
    {
      LcP2PDevice *d = g_ptr_array_index (self->p2p_devices, i);
      /* Active Wi-Fi Direct scans interrupt the radio; only while a person has
       * the menu open, and never during a session. */
      gboolean discover = self->discovering && self->wifi_direct && self->active && self->sessions->len == 0;

      if (d->provider)
        g_object_set (d->provider, "discover", discover, NULL);
    }
}

static void
p2p_device_ensure_provider (LcBackend *self, LcP2PDevice *d)
{
  NMDeviceState state = nm_device_get_state (d->device);

  if (state > NM_DEVICE_STATE_UNAVAILABLE && !d->provider)
    {
      g_message ("Wi-Fi P2P device %s is available", nm_device_get_iface (d->device));
      d->provider = nd_wfd_p2p_provider_new (self->nm_client, d->device);
      g_signal_connect_object (d->provider, "sink-added", G_CALLBACK (p2p_sink_added_cb), self, G_CONNECT_SWAPPED);
      g_signal_connect_object (d->provider, "sink-removed", G_CALLBACK (p2p_sink_removed_cb), self, G_CONNECT_SWAPPED);
      /* The provider only reports peers found after it exists. */
      {
        g_autoptr(GList) sinks = nd_provider_get_sinks (ND_PROVIDER (d->provider));
        for (GList *l = sinks; l; l = l->next)
          p2p_sink_added_cb (self, l->data, ND_PROVIDER (d->provider));
      }
    }
  else if (state <= NM_DEVICE_STATE_UNAVAILABLE && d->provider)
    {
      g_autoptr(GList) sinks = nd_provider_get_sinks (ND_PROVIDER (d->provider));

      g_message ("Wi-Fi P2P device %s is unavailable", nm_device_get_iface (d->device));
      for (GList *l = sinks; l; l = l->next)
        p2p_sink_removed_cb (self, l->data, ND_PROVIDER (d->provider));
      g_signal_handlers_disconnect_by_data (d->provider, self);
      g_object_set (d->provider, "discover", FALSE, NULL);
      g_clear_object (&d->provider);
    }
}

static void
p2p_device_state_cb (LcBackend *self, guint new_state, guint old_state, guint reason, NMDevice *device)
{
  for (guint i = 0; i < self->p2p_devices->len; i++)
    {
      LcP2PDevice *d = g_ptr_array_index (self->p2p_devices, i);
      if (d->device == device)
        p2p_device_ensure_provider (self, d);
    }
  p2p_apply_discovery (self);
  update_availability (self);
}

static void
p2p_device_free (LcP2PDevice *d)
{
  if (d->provider)
    g_object_set (d->provider, "discover", FALSE, NULL);
  g_clear_object (&d->provider);
  g_clear_object (&d->device);
  g_free (d);
}

static void
nm_device_added_cb (LcBackend *self, NMDevice *device, NMClient *client)
{
  if (NM_IS_DEVICE_WIFI_P2P (device))
    {
      LcP2PDevice *d = g_new0 (LcP2PDevice, 1);

      d->device = g_object_ref (device);
      g_ptr_array_add (self->p2p_devices, d);
      g_signal_connect_object (device, "state-changed", G_CALLBACK (p2p_device_state_cb), self, G_CONNECT_SWAPPED);
      p2p_device_ensure_provider (self, d);
      p2p_apply_discovery (self);
    }
  else
    {
      g_signal_connect_object (device, "state-changed", G_CALLBACK (update_availability), self, G_CONNECT_SWAPPED);
    }
  update_availability (self);
}

static void
nm_device_removed_cb (LcBackend *self, NMDevice *device, NMClient *client)
{
  g_signal_handlers_disconnect_by_data (device, self);

  for (guint i = 0; i < self->p2p_devices->len; i++)
    {
      LcP2PDevice *d = g_ptr_array_index (self->p2p_devices, i);

      if (d->device != device)
        continue;
      g_message ("Wi-Fi P2P device %s was removed", nm_device_get_iface (device));
      if (d->provider)
        {
          g_autoptr(GList) sinks = nd_provider_get_sinks (ND_PROVIDER (d->provider));
          for (GList *l = sinks; l; l = l->next)
            p2p_sink_removed_cb (self, l->data, ND_PROVIDER (d->provider));
          g_signal_handlers_disconnect_by_data (d->provider, self);
        }
      g_ptr_array_remove_index (self->p2p_devices, i);
      break;
    }
  update_availability (self);
}

static LcSession *
find_pin_session (const gchar *peer_address, gpointer user_data)
{
  LcBackend *self = user_data;

  for (guint i = 0; i < self->sessions->len; i++)
    {
      LcSession *session = g_ptr_array_index (self->sessions, i);
      if (lc_session_wants_pin (session, peer_address))
        return session;
    }
  return NULL;
}

static void
nm_running_cb (LcBackend *self, GParamSpec *pspec, NMClient *client)
{
  self->nm_failed = !nm_client_get_nm_running (client);
  g_message ("NetworkManager %s", self->nm_failed ? "stopped" : "started");
  if (!self->nm_failed && !self->agent && lc_nm_supports_wps_pin ())
    self->agent = lc_secret_agent_new (find_pin_session, self, NULL);
  update_availability (self);
}

static void
nm_client_ready_cb (GObject *source, GAsyncResult *res, gpointer user_data)
{
  g_autoptr(GError) error = NULL;
  LcBackend *self;
  NMClient *client = nm_client_new_finish (res, &error);
  const GPtrArray *devices;

  if (!client)
    {
      if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
        return;
      self = user_data;
      g_message ("NetworkManager is not available (%s); Wi-Fi Direct is off", error->message);
      self->nm_failed = TRUE;
      update_availability (self);
      return;
    }

  self = user_data;
  self->nm_client = client;
  self->nm_ready = TRUE;

  if (!nm_client_get_nm_running (client))
    {
      g_message ("NetworkManager is not running; Wi-Fi Direct is off");
      self->nm_failed = TRUE;
    }
  else
    {
      g_message ("NetworkManager %s; WPS PIN pairing for Wi-Fi Direct %s", nm_client_get_version (client),
                 lc_nm_supports_wps_pin () ? "supported" : "not supported (push-button only)");
    }

  g_signal_connect_object (client, "device-added", G_CALLBACK (nm_device_added_cb), self, G_CONNECT_SWAPPED);
  g_signal_connect_object (client, "device-removed", G_CALLBACK (nm_device_removed_cb), self, G_CONNECT_SWAPPED);
  g_signal_connect_object (client, "notify::" NM_CLIENT_WIRELESS_ENABLED, G_CALLBACK (update_availability), self, G_CONNECT_SWAPPED);
  g_signal_connect_object (client, "notify::" NM_CLIENT_NM_RUNNING, G_CALLBACK (nm_running_cb), self, G_CONNECT_SWAPPED);

  devices = nm_client_get_devices (client);
  for (guint i = 0; devices && i < devices->len; i++)
    nm_device_added_cb (self, g_ptr_array_index (devices, i), client);

  if (!self->nm_failed && lc_nm_supports_wps_pin ())
    {
      g_autoptr(GError) agent_error = NULL;

      self->agent = lc_secret_agent_new (find_pin_session, self, &agent_error);
      if (!self->agent)
        g_warning ("could not register the Wi-Fi Direct PIN secret agent: %s", agent_error->message);
    }

  update_availability (self);
}

/* MS-MICE ****************************************************************/

static void
mice_sink_added_cb (LcBackend *self, NdSink *sink, NdProvider *provider)
{
  NdWFDMiceSink *mice = ND_WFD_MICE_SINK (sink);
  g_autofree gchar *name = NULL, *ip = NULL, *p2p_mac = NULL, *id = NULL;
  gint iface = 0;
  gchar ifname[IF_NAMESIZE] = { 0 };
  LcMiceInfo info = { 0 };
  LcEndpoint *ep;

  g_object_get (sink, "name", &name, "ip", &ip, "p2p-mac", &p2p_mac, "interface", &iface, NULL);
  info.name = name;
  info.address = ip;
  info.p2p_mac = p2p_mac;
  info.hostname = nd_wfd_mice_sink_get_hostname (mice);
  info.txt_records = nd_wfd_mice_sink_get_txt_records (mice);
  if (iface > 0 && if_indextoname (iface, ifname))
    info.interface = ifname;

  id = lc_endpoint_id_mice (&info);
  ep = g_hash_table_lookup (self->endpoints, id);
  if (!ep)
    {
      ep = g_new0 (LcEndpoint, 1);
      ep->id = g_strdup (id);
      ep->kind = LC_ENDPOINT_MICE;
      g_hash_table_insert (self->endpoints, ep->id, ep);
    }
  g_set_object (&ep->sink, sink);
  set_info (self, ep, lc_endpoint_info_mice (&info));
}

static void
mice_sink_removed_cb (LcBackend *self, NdSink *sink, NdProvider *provider)
{
  GHashTableIter iter;
  LcEndpoint *ep;

  g_hash_table_iter_init (&iter, self->endpoints);
  while (g_hash_table_iter_next (&iter, NULL, (gpointer *) &ep))
    if (ep->sink == sink)
      {
        remove_endpoint (self, ep);
        return;
      }
}

static void
avahi_state_cb (LcBackend *self, GaClientState state, GaClient *client)
{
  gboolean running = state == GA_CLIENT_STATE_S_RUNNING;

  g_debug ("Avahi client state %d", state);
  if (running == self->avahi_running)
    return;
  self->avahi_running = running;
  g_message ("Avahi is %s", running ? "running; browsing for _display._tcp (MS-MICE)" : "not running; MS-MICE is off");

  if (running && !self->mice_browsing)
    {
      self->mice_provider = nd_wfd_mice_provider_new (self->avahi_client);
      g_signal_connect_object (self->mice_provider, "sink-added", G_CALLBACK (mice_sink_added_cb), self, G_CONNECT_SWAPPED);
      g_signal_connect_object (self->mice_provider, "sink-removed", G_CALLBACK (mice_sink_removed_cb), self, G_CONNECT_SWAPPED);
      self->mice_browsing = nd_wfd_mice_provider_browse (self->mice_provider, NULL);
    }
  update_availability (self);
}

static void
start_avahi (LcBackend *self)
{
  g_autoptr(GError) error = NULL;

  self->avahi_client = ga_client_new (GA_CLIENT_FLAG_NO_FAIL);
  g_signal_connect_object (self->avahi_client, "state-changed", G_CALLBACK (avahi_state_cb), self, G_CONNECT_SWAPPED);
  if (!ga_client_start (self->avahi_client, &error))
    g_message ("Avahi client could not start: %s", error ? error->message : "unknown");
}

/* Test and manual endpoints *********************************************/

static void
add_static_endpoints (LcBackend *self)
{
  const gchar *mice = g_getenv ("LUMA_CAST_MIRACAST_STATIC_MICE");

  if (mice && *mice)
    {
      g_auto(GStrv) entries = g_strsplit (mice, ";", 0);

      for (gchar **e = entries; *e; e++)
        {
          g_auto(GStrv) parts = g_strsplit (*e, "=", 2);
          g_autoptr(NdWFDMiceSink) sink = NULL;

          if (g_strv_length (parts) != 2 || !*parts[0] || !*parts[1])
            continue;
          sink = nd_wfd_mice_sink_new (parts[0], parts[1], NULL, 0);
          g_object_set_data (G_OBJECT (sink), "luma-static", GINT_TO_POINTER (TRUE));
          g_message ("static MS-MICE endpoint %s at %s", parts[0], parts[1]);
          mice_sink_added_cb (self, ND_SINK (sink), NULL);
          self->static_endpoints = TRUE;
        }
    }

  if (g_strcmp0 (g_getenv ("LUMA_CAST_MIRACAST_DIRECT_ENDPOINT"), "1") == 0)
    {
      LcEndpoint *ep = g_new0 (LcEndpoint, 1);
      g_auto(GVariantBuilder) b = G_VARIANT_BUILDER_INIT (G_VARIANT_TYPE_VARDICT);
      const gchar *sources[] = { "screen", "extend", "display", "app", NULL };

      ep->id = g_strdup ("direct:rtsp");
      ep->kind = LC_ENDPOINT_DIRECT;
      ep->sink = ND_SINK (nd_dummy_wfd_sink_new ());
      g_variant_builder_add (&b, "{sv}", "protocol", g_variant_new_string ("miracast"));
      g_variant_builder_add (&b, "{sv}", "name", g_variant_new_string ("Direct RTSP test receiver"));
      g_variant_builder_add (&b, "{sv}", "kind", g_variant_new_string ("unknown"));
      g_variant_builder_add (&b, "{sv}", "sources", g_variant_new_strv (sources, -1));
      g_variant_builder_add (&b, "{sv}", "wifi-direct", g_variant_new_boolean (FALSE));
      ep->info = g_variant_ref_sink (g_variant_builder_end (&b));
      g_hash_table_insert (self->endpoints, ep->id, ep);
      g_message ("direct RTSP test endpoint enabled (LUMA_CAST_MIRACAST_DIRECT_ENDPOINT=1)");
      self->static_endpoints = TRUE;
    }
}

/* Availability ***********************************************************/

static void
refresh_endpoint (LcBackend *self, LcEndpoint *ep)
{
  if (ep->kind == LC_ENDPOINT_P2P)
    set_info (self, ep, p2p_info_for_sink (self, ND_WFD_P2P_SINK (ep->sink)));
  else
    announce (self, ep);
}

static void
update_availability (LcBackend *self)
{
  const gchar *p2p_reason = "";
  gboolean p2p = p2p_usable (self, &p2p_reason);
  gboolean mice = mice_usable (self);
  gboolean available = p2p || mice || self->static_endpoints;
  const gchar *reason = "";
  GHashTableIter iter;
  LcEndpoint *ep;

  if (!available)
    {
      if (g_str_equal (p2p_reason, "starting"))
        reason = "starting";
      else if (!self->avahi_running && (g_str_equal (p2p_reason, "no-networkmanager")))
        reason = "no-avahi";
      else
        reason = p2p_reason;
    }

  g_hash_table_iter_init (&iter, self->endpoints);
  while (g_hash_table_iter_next (&iter, NULL, (gpointer *) &ep))
    announce (self, ep);

  if (available != self->available || g_strcmp0 (reason, self->unavailable_reason) != 0)
    {
      self->available = available;
      self->unavailable_reason = reason;
      g_message ("available: %s%s%s (Wi-Fi Direct: %s; MS-MICE: %s)", available ? "yes" : "no",
                 *reason ? ", " : "", reason, p2p ? "yes" : p2p_reason, mice ? "yes" : "no");
      g_signal_emit (self, signals[SIGNAL_AVAILABILITY_CHANGED], 0);
    }
}

/* Public *****************************************************************/

void
lc_backend_start_discovery (LcBackend *self, gboolean wifi_direct, gboolean active)
{
  gboolean was = self->discovering;
  GHashTableIter iter;
  LcEndpoint *ep;

  self->wifi_direct = wifi_direct;
  self->active = active;

  if (!was)
    {
      self->discovering = TRUE;
      g_message ("discovery started (wifi-direct=%d, active=%d)", wifi_direct, active);
      g_signal_emit (self, signals[SIGNAL_DISCOVERING_CHANGED], 0);
    }

  p2p_apply_discovery (self);

  /* Re-emit everything known, and refresh P2P peers that may have become sinks. */
  g_hash_table_iter_init (&iter, self->endpoints);
  while (g_hash_table_iter_next (&iter, NULL, (gpointer *) &ep))
    {
      if (!was)
        ep->announced = FALSE;
      if (ep->kind == LC_ENDPOINT_P2P)
        refresh_endpoint (self, ep);
      else
        announce (self, ep);
    }
}

void
lc_backend_stop_discovery (LcBackend *self)
{
  GHashTableIter iter;
  LcEndpoint *ep;

  if (!self->discovering)
    return;
  self->discovering = FALSE;
  p2p_apply_discovery (self);

  /* No EndpointRemoved: the list stays valid; re-added on the next start. */
  g_hash_table_iter_init (&iter, self->endpoints);
  while (g_hash_table_iter_next (&iter, NULL, (gpointer *) &ep))
    ep->announced = FALSE;

  g_message ("discovery stopped");
  g_signal_emit (self, signals[SIGNAL_DISCOVERING_CHANGED], 0);
}

gboolean
lc_backend_get_discovering (LcBackend *self)
{
  return self->discovering;
}

GVariant *
lc_backend_get_endpoints (LcBackend *self)
{
  g_auto(GVariantBuilder) b = G_VARIANT_BUILDER_INIT (G_VARIANT_TYPE ("a{sa{sv}}"));
  GHashTableIter iter;
  LcEndpoint *ep;

  g_hash_table_iter_init (&iter, self->endpoints);
  while (g_hash_table_iter_next (&iter, NULL, (gpointer *) &ep))
    if (endpoint_visible (self, ep))
      g_variant_builder_add (&b, "{s@a{sv}}", ep->id, ep->info);

  return g_variant_builder_end (&b);
}

static void
session_ended_cb (LcBackend *self, const gchar *code, const gchar *message, LcSession *session)
{
  g_signal_handlers_disconnect_by_data (session, self);
  g_ptr_array_remove (self->sessions, session);
  p2p_apply_discovery (self);
  g_signal_emit (self, signals[SIGNAL_SESSION_ENDED], 0, session);
}

LcSession *
lc_backend_connect (LcBackend *self, const gchar *endpoint_id, const LcConnectOptions *options, GError **error)
{
  LcEndpoint *ep = g_hash_table_lookup (self->endpoints, endpoint_id);
  LcSession *session;

  if (!ep || !ep->info)
    {
      g_set_error (error, LC_ERROR, LC_ERROR_NOT_FOUND, "unknown endpoint %s", endpoint_id);
      return NULL;
    }
  /* A Wi-Fi Direct receiver hidden by the setting or by the adapter still gets
   * a session, which ends at once with wifi-direct-disabled or -busy: the core
   * can then tell the person why instead of reporting a backend failure. */
  if (!endpoint_visible (self, ep) && ep->kind != LC_ENDPOINT_P2P)
    {
      g_set_error (error, LC_ERROR, LC_ERROR_UNAVAILABLE, "endpoint %s is not reachable now", endpoint_id);
      return NULL;
    }
  if (self->sessions->len >= 1)
    {
      g_set_error (error, LC_ERROR, LC_ERROR_BUSY, "a Miracast session is already active");
      return NULL;
    }

  /* A direct test sink cannot be restarted once used; give each session a fresh one. */
  if (ep->kind == LC_ENDPOINT_DIRECT)
    {
      g_clear_object (&ep->sink);
      ep->sink = ND_SINK (nd_dummy_wfd_sink_new ());
    }

  {
    LcConnectOptions effective = *options;

    if (ep->kind == LC_ENDPOINT_P2P && !self->wifi_direct)
      effective.wifi_direct_denied = TRUE;
    session = lc_session_new (endpoint_id, ep->kind, ep->sink, self->nm_client, &effective);
  }
  g_ptr_array_add (self->sessions, g_object_ref (session));
  g_signal_connect_object (session, "ended", G_CALLBACK (session_ended_cb), self, G_CONNECT_SWAPPED);
  p2p_apply_discovery (self);

  return session;
}

gboolean
lc_backend_get_available (LcBackend *self, const gchar **reason)
{
  if (reason)
    *reason = self->unavailable_reason ? self->unavailable_reason : "";
  return self->available;
}

static gboolean
have_element (const gchar *name)
{
  g_autoptr(GstElementFactory) factory = gst_element_factory_find (name);
  return factory != NULL;
}

GVariant *
lc_backend_get_capabilities (LcBackend *self)
{
  g_auto(GVariantBuilder) b = G_VARIANT_BUILDER_INIT (G_VARIANT_TYPE_VARDICT);
  const gchar *transports[3] = { "fd", NULL, NULL };
  const gchar *video_codecs[] = { "h264", NULL };
  const gchar *audio_codecs[3] = { "aac", NULL, NULL };

  /* PipeWire input is only offered when this backend can actually encode it. */
  if (have_element ("pipewiresrc") && wfd_media_factory_have_h264_encoder ())
    transports[1] = "pipewire";
  if (have_element ("fdkaacenc") || have_element ("avenc_aac") || have_element ("faac"))
    audio_codecs[1] = "pcm";

  g_variant_builder_add (&b, "{sv}", "transports", g_variant_new_strv (transports, -1));
  g_variant_builder_add (&b, "{sv}", "video-codecs", g_variant_new_strv (video_codecs, -1));
  g_variant_builder_add (&b, "{sv}", "audio-codecs", g_variant_new_strv (audio_codecs, -1));
  g_variant_builder_add (&b, "{sv}", "media", g_variant_new_boolean (FALSE));
  g_variant_builder_add (&b, "{sv}", "needs-wifi-direct", g_variant_new_boolean (FALSE));
  g_variant_builder_add (&b, "{sv}", "max-sessions", g_variant_new_uint32 (1));

  /* Luma additions within version 1 (dictionaries may gain keys), updated
   * with PropertiesChanged: whether Wi-Fi Direct itself is usable now, which
   * is what the core's WifiDirectAvailable needs. Available alone is also
   * true when only MS-MICE works. */
  {
    const gchar *p2p_reason = "";
    gboolean p2p = p2p_usable (self, &p2p_reason);

    g_variant_builder_add (&b, "{sv}", "wifi-direct-available", g_variant_new_boolean (p2p));
    g_variant_builder_add (&b, "{sv}", "wifi-direct-reason", g_variant_new_string (p2p ? "" : p2p_reason));
    g_variant_builder_add (&b, "{sv}", "available", g_variant_new_boolean (self->available));
  }

  return g_variant_builder_end (&b);
}

gboolean
lc_backend_is_idle (LcBackend *self)
{
  return !self->discovering && self->sessions->len == 0;
}

static void
lc_backend_dispose (GObject *object)
{
  LcBackend *self = LC_BACKEND (object);

  g_cancellable_cancel (self->cancellable);
  if (self->sessions)
    {
      for (guint i = 0; i < self->sessions->len; i++)
        lc_session_stop (g_ptr_array_index (self->sessions, i));
    }
  g_clear_object (&self->agent);
  g_clear_pointer (&self->endpoints, g_hash_table_unref);
  g_clear_pointer (&self->p2p_devices, g_ptr_array_unref);
  g_clear_object (&self->mice_provider);
  g_clear_object (&self->avahi_client);
  g_clear_object (&self->nm_client);
  g_clear_object (&self->cancellable);

  G_OBJECT_CLASS (lc_backend_parent_class)->dispose (object);
}

static void
lc_backend_finalize (GObject *object)
{
  LcBackend *self = LC_BACKEND (object);

  g_clear_pointer (&self->sessions, g_ptr_array_unref);
  G_OBJECT_CLASS (lc_backend_parent_class)->finalize (object);
}

static void
lc_backend_class_init (LcBackendClass *klass)
{
  GObjectClass *object_class = G_OBJECT_CLASS (klass);

  object_class->dispose = lc_backend_dispose;
  object_class->finalize = lc_backend_finalize;

  signals[SIGNAL_ENDPOINT_ADDED] =
    g_signal_new ("endpoint-added", LC_TYPE_BACKEND, G_SIGNAL_RUN_LAST, 0, NULL, NULL, NULL,
                  G_TYPE_NONE, 2, G_TYPE_STRING, G_TYPE_VARIANT);
  signals[SIGNAL_ENDPOINT_CHANGED] =
    g_signal_new ("endpoint-changed", LC_TYPE_BACKEND, G_SIGNAL_RUN_LAST, 0, NULL, NULL, NULL,
                  G_TYPE_NONE, 2, G_TYPE_STRING, G_TYPE_VARIANT);
  signals[SIGNAL_ENDPOINT_REMOVED] =
    g_signal_new ("endpoint-removed", LC_TYPE_BACKEND, G_SIGNAL_RUN_LAST, 0, NULL, NULL, NULL,
                  G_TYPE_NONE, 1, G_TYPE_STRING);
  signals[SIGNAL_AVAILABILITY_CHANGED] =
    g_signal_new ("availability-changed", LC_TYPE_BACKEND, G_SIGNAL_RUN_LAST, 0, NULL, NULL, NULL,
                  G_TYPE_NONE, 0);
  signals[SIGNAL_DISCOVERING_CHANGED] =
    g_signal_new ("discovering-changed", LC_TYPE_BACKEND, G_SIGNAL_RUN_LAST, 0, NULL, NULL, NULL,
                  G_TYPE_NONE, 0);
  signals[SIGNAL_SESSION_ENDED] =
    g_signal_new ("session-ended", LC_TYPE_BACKEND, G_SIGNAL_RUN_LAST, 0, NULL, NULL, NULL,
                  G_TYPE_NONE, 1, LC_TYPE_SESSION);
}

static void
lc_backend_init (LcBackend *self)
{
  self->cancellable = g_cancellable_new ();
  self->endpoints = g_hash_table_new_full (g_str_hash, g_str_equal, NULL, (GDestroyNotify) lc_endpoint_free);
  self->p2p_devices = g_ptr_array_new_with_free_func ((GDestroyNotify) p2p_device_free);
  self->sessions = g_ptr_array_new_with_free_func (g_object_unref);
  self->unavailable_reason = "starting";
  self->wifi_direct = TRUE;
}

LcBackend *
lc_backend_new (void)
{
  LcBackend *self = g_object_new (LC_TYPE_BACKEND, NULL);

  add_static_endpoints (self);
  if (g_strcmp0 (g_getenv ("LUMA_CAST_MIRACAST_NO_AVAHI"), "1") != 0)
    start_avahi (self);
  if (g_strcmp0 (g_getenv ("LUMA_CAST_MIRACAST_NO_NETWORKMANAGER"), "1") != 0)
    nm_client_new_async (self->cancellable, nm_client_ready_cb, self);
  else
    self->nm_failed = TRUE;
  update_availability (self);

  return self;
}
