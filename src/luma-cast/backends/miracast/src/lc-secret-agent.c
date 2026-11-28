/* SPDX-License-Identifier: GPL-3.0-or-later
 * SPDX-FileCopyrightText: 2026 Project Luma contributors
 */
#define G_LOG_DOMAIN "LumaCastMiracast"

#include "lc-secret-agent.h"
#include "lc-wps.h"

struct _LcSecretAgent
{
  NMSecretAgentOld      parent_instance;
  LcFindPinSessionFunc  find_session;
  gpointer              find_data;
  GList                *requests;
};

G_DEFINE_TYPE (LcSecretAgent, lc_secret_agent, NM_TYPE_SECRET_AGENT_OLD)

typedef struct
{
  LcSecretAgent                  *agent;
  LcSession                      *session;
  NMConnection                   *connection;
  gchar                          *connection_path;
  NMSecretAgentOldGetSecretsFunc  callback;
  gpointer                        callback_data;
} PinRequest;

static void
pin_request_free (PinRequest *req)
{
  g_clear_object (&req->session);
  g_clear_object (&req->connection);
  g_free (req->connection_path);
  g_free (req);
}

static void
pin_reply_cb (const gchar *code, gpointer user_data)
{
  PinRequest *req = user_data;
  NMSecretAgentOld *agent = NM_SECRET_AGENT_OLD (req->agent);

  req->agent->requests = g_list_remove (req->agent->requests, req);

  if (code)
    {
      g_autoptr(GVariant) reply = g_variant_ref_sink (lc_wps_build_nm_secrets (code));
      req->callback (agent, req->connection, reply, NULL, req->callback_data);
    }
  else
    {
      g_autoptr(GError) error = g_error_new_literal (NM_SECRET_AGENT_ERROR,
                                                     NM_SECRET_AGENT_ERROR_USER_CANCELED,
                                                     "the person did not enter a code");
      req->callback (agent, req->connection, NULL, error, req->callback_data);
    }

  pin_request_free (req);
}

static void
agent_get_secrets (NMSecretAgentOld                *agent,
                   NMConnection                    *connection,
                   const gchar                     *connection_path,
                   const gchar                     *setting_name,
                   const gchar                    **hints,
                   NMSecretAgentGetSecretsFlags     flags,
                   NMSecretAgentOldGetSecretsFunc   callback,
                   gpointer                         callback_data)
{
  LcSecretAgent *self = LC_SECRET_AGENT (agent);
  NMSettingWifiP2P *s_p2p = (NMSettingWifiP2P *) nm_connection_get_setting (connection, NM_TYPE_SETTING_WIFI_P2P);
  LcSession *session = NULL;
  PinRequest *req;

  if (g_strcmp0 (setting_name, NM_SETTING_WIFI_P2P_SETTING_NAME) == 0 && s_p2p)
    session = self->find_session (nm_setting_wifi_p2p_get_peer (s_p2p), self->find_data);

  if (!session || !(flags & NM_SECRET_AGENT_GET_SECRETS_FLAG_ALLOW_INTERACTION))
    {
      g_autoptr(GError) error = g_error_new_literal (NM_SECRET_AGENT_ERROR, NM_SECRET_AGENT_ERROR_NO_SECRETS,
                                                     "not a Luma Cast Wi-Fi Direct PIN request");
      callback (agent, connection, NULL, error, callback_data);
      return;
    }

  req = g_new0 (PinRequest, 1);
  req->agent = self;
  req->session = g_object_ref (session);
  req->connection = g_object_ref (connection);
  req->connection_path = g_strdup (connection_path);
  req->callback = callback;
  req->callback_data = callback_data;
  self->requests = g_list_prepend (self->requests, req);

  lc_session_request_pin (session, (flags & NM_SECRET_AGENT_GET_SECRETS_FLAG_REQUEST_NEW) != 0,
                          pin_reply_cb, req);
}

static void
agent_cancel_get_secrets (NMSecretAgentOld *agent, const gchar *connection_path, const gchar *setting_name)
{
  LcSecretAgent *self = LC_SECRET_AGENT (agent);

  for (GList *l = self->requests; l; l = l->next)
    {
      PinRequest *req = l->data;

      if (g_strcmp0 (req->connection_path, connection_path) == 0)
        {
          /* Closing the prompt replies through pin_reply_cb (cancelled). */
          lc_session_cancel_pin_request (req->session);
          return;
        }
    }
}

static void
agent_save_secrets (NMSecretAgentOld *agent, NMConnection *connection, const gchar *connection_path,
                    NMSecretAgentOldSaveSecretsFunc callback, gpointer callback_data)
{
  /* Codes are never stored (contract section 4). */
  callback (agent, connection, NULL, callback_data);
}

static void
agent_delete_secrets (NMSecretAgentOld *agent, NMConnection *connection, const gchar *connection_path,
                      NMSecretAgentOldDeleteSecretsFunc callback, gpointer callback_data)
{
  callback (agent, connection, NULL, callback_data);
}

static void
lc_secret_agent_class_init (LcSecretAgentClass *klass)
{
  NMSecretAgentOldClass *agent_class = NM_SECRET_AGENT_OLD_CLASS (klass);

  agent_class->get_secrets = agent_get_secrets;
  agent_class->cancel_get_secrets = agent_cancel_get_secrets;
  agent_class->save_secrets = agent_save_secrets;
  agent_class->delete_secrets = agent_delete_secrets;
}

static void
lc_secret_agent_init (LcSecretAgent *self)
{
}

LcSecretAgent *
lc_secret_agent_new (LcFindPinSessionFunc find_session, gpointer user_data, GError **error)
{
  LcSecretAgent *self = g_initable_new (LC_TYPE_SECRET_AGENT, NULL, error,
                                        NM_SECRET_AGENT_OLD_IDENTIFIER, "org.projectluma.Cast1.Backend.Miracast",
                                        NM_SECRET_AGENT_OLD_CAPABILITIES, NM_SECRET_AGENT_CAPABILITY_NONE,
                                        NULL);
  if (self)
    {
      self->find_session = find_session;
      self->find_data = user_data;
    }
  return self;
}
