/* SPDX-License-Identifier: Apache-2.0 */
#pragma once
#include <gio/gio.h>
/* SIT modems (Exynos): sit-lpa owns the eUICC channel through sit-proxy and
 * serves the same owned-FD wire to lpac via luma-esim-sit-relay. Used whenever
 * sit-proxy is listening; everything above the wire is shared. */
#define LUMA_SIT_OWNER "sit-proxy"
#ifndef LUMA_SIT_PATH
#define LUMA_SIT_PATH "/run/sit-proxy"
#endif
typedef struct LumaSitTransport LumaSitTransport;
gboolean luma_sit_transport_selected(void);
/* Nonzero card epoch: changes when sit-proxy (and so the modem link) restarts. */
guint64 luma_sit_current_epoch(void);
/* expected_epoch 0 accepts the current epoch. *lpac_fd receives lpac's end. */
LumaSitTransport *luma_sit_transport_open(guint64 expected_epoch,guint64 *epoch,gint *lpac_fd,GError **error);
/* Terminal proof: sit-lpa exited 0, so its channel is closed. */
gboolean luma_sit_transport_wait_terminal(LumaSitTransport *,GError **);
void luma_sit_transport_destroy(LumaSitTransport *);
/* After a verified enable/disable, start the device unit that reloads the card. */
void luma_sit_card_reload(GDBusConnection *);
