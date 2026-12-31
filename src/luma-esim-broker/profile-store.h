/* SPDX-License-Identifier: Apache-2.0 */
#pragma once
#include <gio/gio.h>
#include <json-glib/json-glib.h>

typedef struct {
  char *handle, *selector, *name, *nickname, *provider;
  gboolean enabled;
} LumaEsimProfile;
typedef struct {
  char *generation, *sender;
  GPtrArray *profiles;
} LumaEsimStore;
void luma_esim_store_clear (LumaEsimStore *store);
gboolean luma_esim_store_load (LumaEsimStore *store, const char *sender,
                               const guint8 *json, gsize size, GError **error);
GVariant *luma_esim_store_public (const LumaEsimStore *store);
const LumaEsimProfile *luma_esim_store_select (const LumaEsimStore *store, const char *sender,
                                       const char *generation, const char *handle);
gboolean luma_esim_store_equal (const LumaEsimStore *a, const LumaEsimStore *b);

/* NULL is invalid; an empty array proves no pending carrier notifications. */
GArray *luma_esim_notification_sequences(const guint8 *data,gsize size);

/* Why a download was refused. Each code is a D-Bus error name for Settings,
 * org.projectluma.ESim1.<name>; the texts of a server are never passed on. */
typedef enum {
  LUMA_ESIM_REFUSAL_CODE_REFUSED,              /* unknown, mistyped or used */
  LUMA_ESIM_REFUSAL_CODE_EXPIRED,
  LUMA_ESIM_REFUSAL_WRONG_DEVICE,              /* made for another chip or kind of device */
  LUMA_ESIM_REFUSAL_NOT_RELEASED,              /* the carrier has not released the plan yet */
  LUMA_ESIM_REFUSAL_CONFIRMATION_CODE_REQUIRED,
  LUMA_ESIM_REFUSAL_CONFIRMATION_CODE_WRONG,
  LUMA_ESIM_REFUSAL_CONFIRMATION_CODE_LOCKED,  /* too many wrong ones */
  LUMA_ESIM_REFUSAL_SERVER_UNREACHABLE,        /* offline, or a wrong address */
  LUMA_ESIM_REFUSAL_SERVER_UNTRUSTED,          /* no certificate the GSMA root signed */
  LUMA_ESIM_REFUSAL_SERVER_FAILED,
  LUMA_ESIM_REFUSAL_NO_ROOM,
  LUMA_ESIM_REFUSAL_ALREADY_INSTALLED,
} LumaEsimRefusal;
#define LUMA_ESIM_REFUSAL (luma_esim_refusal_quark())
GQuark luma_esim_refusal_quark(void);
/* The output of a failed `lpac profile download`. NULL: no known reason. */
GError *luma_esim_download_refusal(const guint8 *data,gsize size);
