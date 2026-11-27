/* SPDX-License-Identifier: GPL-3.0-or-later
 * SPDX-FileCopyrightText: 2026 Project Luma contributors
 */
#include "lc-errors.h"

#include <gio/gio.h>
#include <NetworkManager.h>

const gchar *
lc_nm_reason_to_string (guint reason)
{
  switch (reason)
    {
    case NM_DEVICE_STATE_REASON_NONE: return "none";
    case NM_DEVICE_STATE_REASON_UNKNOWN: return "unknown";
    case NM_DEVICE_STATE_REASON_NOW_MANAGED: return "now-managed";
    case NM_DEVICE_STATE_REASON_NOW_UNMANAGED: return "now-unmanaged";
    case NM_DEVICE_STATE_REASON_CONFIG_FAILED: return "config-failed";
    case NM_DEVICE_STATE_REASON_IP_CONFIG_UNAVAILABLE: return "ip-config-unavailable";
    case NM_DEVICE_STATE_REASON_IP_CONFIG_EXPIRED: return "ip-config-expired";
    case NM_DEVICE_STATE_REASON_NO_SECRETS: return "no-secrets";
    case NM_DEVICE_STATE_REASON_SUPPLICANT_DISCONNECT: return "supplicant-disconnect";
    case NM_DEVICE_STATE_REASON_SUPPLICANT_CONFIG_FAILED: return "supplicant-config-failed";
    case NM_DEVICE_STATE_REASON_SUPPLICANT_FAILED: return "supplicant-failed";
    case NM_DEVICE_STATE_REASON_SUPPLICANT_TIMEOUT: return "supplicant-timeout";
    case NM_DEVICE_STATE_REASON_DHCP_START_FAILED: return "dhcp-start-failed";
    case NM_DEVICE_STATE_REASON_DHCP_ERROR: return "dhcp-error";
    case NM_DEVICE_STATE_REASON_DHCP_FAILED: return "dhcp-failed";
    case NM_DEVICE_STATE_REASON_FIRMWARE_MISSING: return "firmware-missing";
    case NM_DEVICE_STATE_REASON_REMOVED: return "removed";
    case NM_DEVICE_STATE_REASON_SLEEPING: return "sleeping";
    case NM_DEVICE_STATE_REASON_CONNECTION_REMOVED: return "connection-removed";
    case NM_DEVICE_STATE_REASON_USER_REQUESTED: return "user-requested";
    case NM_DEVICE_STATE_REASON_CARRIER: return "carrier";
    case NM_DEVICE_STATE_REASON_SUPPLICANT_AVAILABLE: return "supplicant-available";
    case NM_DEVICE_STATE_REASON_DEPENDENCY_FAILED: return "dependency-failed";
    case NM_DEVICE_STATE_REASON_NEW_ACTIVATION: return "new-activation";
    case NM_DEVICE_STATE_REASON_PARENT_CHANGED: return "parent-changed";
    case NM_DEVICE_STATE_REASON_PARENT_MANAGED_CHANGED: return "parent-managed-changed";
    case NM_DEVICE_STATE_REASON_PEER_NOT_FOUND: return "peer-not-found";
    default: return "other";
    }
}

static const gchar *
lost_or (const LcP2PContext *ctx, const gchar *connecting_code)
{
  return ctx->phase == LC_PHASE_CONNECTING ? connecting_code : LC_ENDED_LOST_CONNECTION;
}

const gchar *
lc_error_from_device_reason (guint reason, const LcP2PContext *ctx, gchar **message)
{
  const gchar *code;
  const gchar *why;

  if (!ctx->wifi_enabled)
    {
      code = LC_ENDED_WIFI_DIRECT_DISABLED;
      why = "Wi-Fi is turned off";
      goto out;
    }

  switch (reason)
    {
    case NM_DEVICE_STATE_REASON_PEER_NOT_FOUND:
      code = LC_ENDED_NO_ANSWER;
      why = "the receiver is no longer visible over Wi-Fi Direct";
      break;

    case NM_DEVICE_STATE_REASON_SUPPLICANT_TIMEOUT:
      if (ctx->phase != LC_PHASE_CONNECTING)
        {
          code = LC_ENDED_LOST_CONNECTION;
          why = "the Wi-Fi Direct link timed out";
        }
      else if (ctx->pin_method && ctx->codes_submitted > 0)
        {
          code = LC_ENDED_CODE_REJECTED;
          why = "Wi-Fi Direct pairing with the entered code did not complete";
        }
      else
        {
          code = LC_ENDED_NO_ANSWER;
          why = "the receiver did not complete Wi-Fi Direct pairing in time (it may have been declined or not accepted on the receiver)";
        }
      break;

    case NM_DEVICE_STATE_REASON_NO_SECRETS:
      code = ctx->codes_submitted > 0 ? LC_ENDED_CODE_REJECTED : LC_ENDED_DECLINED;
      why = "no usable Wi-Fi Direct PIN was provided";
      break;

    case NM_DEVICE_STATE_REASON_SUPPLICANT_DISCONNECT:
      code = lost_or (ctx, LC_ENDED_DECLINED);
      why = "the receiver ended the Wi-Fi Direct link";
      break;

    case NM_DEVICE_STATE_REASON_SUPPLICANT_FAILED:
    case NM_DEVICE_STATE_REASON_SUPPLICANT_CONFIG_FAILED:
    case NM_DEVICE_STATE_REASON_CONFIG_FAILED:
      code = lost_or (ctx, LC_ENDED_WIFI_DIRECT_BUSY);
      why = ctx->wifi_ap_mode
            ? "the Wi-Fi adapter is running a hotspot and cannot also form a Wi-Fi Direct group"
            : "wpa_supplicant could not form a Wi-Fi Direct group (the adapter may be at its interface or channel limit)";
      break;

    case NM_DEVICE_STATE_REASON_IP_CONFIG_UNAVAILABLE:
    case NM_DEVICE_STATE_REASON_IP_CONFIG_EXPIRED:
    case NM_DEVICE_STATE_REASON_DHCP_START_FAILED:
    case NM_DEVICE_STATE_REASON_DHCP_ERROR:
    case NM_DEVICE_STATE_REASON_DHCP_FAILED:
      code = lost_or (ctx, LC_ENDED_NO_ANSWER);
      why = "no address was assigned on the Wi-Fi Direct link";
      break;

    case NM_DEVICE_STATE_REASON_REMOVED:
    case NM_DEVICE_STATE_REASON_NOW_UNMANAGED:
    case NM_DEVICE_STATE_REASON_FIRMWARE_MISSING:
    case NM_DEVICE_STATE_REASON_SLEEPING:
    case NM_DEVICE_STATE_REASON_SUPPLICANT_AVAILABLE:
      code = lost_or (ctx, LC_ENDED_WIFI_DIRECT_DISABLED);
      why = "the Wi-Fi Direct device went away";
      break;

    case NM_DEVICE_STATE_REASON_NEW_ACTIVATION:
    case NM_DEVICE_STATE_REASON_CONNECTION_REMOVED:
    case NM_DEVICE_STATE_REASON_DEPENDENCY_FAILED:
    case NM_DEVICE_STATE_REASON_PARENT_CHANGED:
    case NM_DEVICE_STATE_REASON_PARENT_MANAGED_CHANGED:
    case NM_DEVICE_STATE_REASON_USER_REQUESTED:
      code = lost_or (ctx, LC_ENDED_WIFI_DIRECT_BUSY);
      why = "another connection took over the Wi-Fi Direct device";
      break;

    default:
      code = lost_or (ctx, LC_ENDED_BACKEND_FAILED);
      why = "the Wi-Fi Direct connection failed";
      break;
    }

out:
  if (message)
    *message = g_strdup_printf ("%s (NetworkManager reason %u: %s)", why, reason,
                                lc_nm_reason_to_string (reason));
  return code;
}

const gchar *
lc_error_from_activation (const GError *error, const LcP2PContext *ctx, gchar **message)
{
  const gchar *code = LC_ENDED_BACKEND_FAILED;
  const gchar *why = "NetworkManager could not start the Wi-Fi Direct connection";

  if (!ctx->wifi_enabled)
    {
      code = LC_ENDED_WIFI_DIRECT_DISABLED;
      why = "Wi-Fi is turned off";
    }
  else if (error && error->domain == NM_MANAGER_ERROR)
    {
      switch (error->code)
        {
        case NM_MANAGER_ERROR_UNKNOWN_DEVICE:
        case NM_MANAGER_ERROR_CONNECTION_NOT_AVAILABLE:
          code = LC_ENDED_WIFI_DIRECT_DISABLED;
          why = "the Wi-Fi Direct device is not available";
          break;
        case NM_MANAGER_ERROR_CONNECTION_ALREADY_ACTIVE:
        case NM_MANAGER_ERROR_DEPENDENCY_FAILED:
          code = LC_ENDED_WIFI_DIRECT_BUSY;
          why = "the Wi-Fi Direct device is busy with another connection";
          break;
        case NM_MANAGER_ERROR_PERMISSION_DENIED:
          code = LC_ENDED_BACKEND_FAILED;
          why = "NetworkManager did not allow this user to start a Wi-Fi Direct connection";
          break;
        default:
          break;
        }
    }
  else if (error && g_error_matches (error, G_DBUS_ERROR, G_DBUS_ERROR_SERVICE_UNKNOWN))
    {
      code = LC_ENDED_WIFI_DIRECT_DISABLED;
      why = "NetworkManager is not running";
    }

  if (message)
    *message = g_strdup_printf ("%s: %s", why, error ? error->message : "no details");
  return code;
}

const gchar *
lc_error_from_mice (const GError *error, LcPhase phase, gchar **message)
{
  const gchar *code;
  const gchar *why;

  if (phase != LC_PHASE_CONNECTING)
    {
      code = LC_ENDED_LOST_CONNECTION;
      why = "the MS-MICE signalling connection failed";
    }
  else if (error && (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CONNECTION_REFUSED) ||
                     g_error_matches (error, G_IO_ERROR, G_IO_ERROR_TIMED_OUT) ||
                     g_error_matches (error, G_IO_ERROR, G_IO_ERROR_HOST_UNREACHABLE) ||
                     g_error_matches (error, G_IO_ERROR, G_IO_ERROR_NETWORK_UNREACHABLE) ||
                     g_error_matches (error, G_RESOLVER_ERROR, G_RESOLVER_ERROR_NOT_FOUND)))
    {
      code = LC_ENDED_NO_ANSWER;
      why = "the receiver did not accept the MS-MICE connection on TCP port 7250";
    }
  else if (error && g_error_matches (error, G_IO_ERROR, G_IO_ERROR_ADDRESS_IN_USE))
    {
      code = LC_ENDED_BACKEND_FAILED;
      why = "the RTSP port 7236 is in use on this computer";
    }
  else if (error && g_error_matches (error, G_IO_ERROR, G_IO_ERROR_NOT_SUPPORTED))
    {
      code = LC_ENDED_BACKEND_FAILED;
      why = "a required GStreamer element is missing";
    }
  else
    {
      code = LC_ENDED_NO_ANSWER;
      why = "the MS-MICE connection failed";
    }

  if (message)
    *message = g_strdup_printf ("%s: %s", why, error ? error->message : "no details");
  return code;
}

const gchar *
lc_error_from_rtsp_closed (gboolean teardown, LcPhase phase, gchar **message)
{
  const gchar *code;
  const gchar *why;

  switch (phase)
    {
    case LC_PHASE_STREAMING:
      code = teardown ? LC_ENDED_CLEAN : LC_ENDED_LOST_CONNECTION;
      why = teardown ? "the receiver stopped the session" : "the RTSP connection to the receiver was lost";
      break;
    case LC_PHASE_CONNECTED:
      code = teardown ? LC_ENDED_DECLINED : LC_ENDED_BACKEND_FAILED;
      why = teardown ? "the receiver ended the session before playing"
                     : "the receiver closed the RTSP connection during format negotiation (M4/M5)";
      break;
    case LC_PHASE_CONNECTING:
    default:
      code = LC_ENDED_NO_ANSWER;
      why = "the receiver closed the RTSP connection during the capability exchange (M1-M3)";
      break;
    }

  if (message)
    *message = g_strdup (why);
  return code;
}
