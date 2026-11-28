/* nd-wfd-mice-sink.h
 *
 * Copyright 2022 Christian Glombek <lorbus@fedoraproject.org>
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation, either version 3 of the License, or
 * (at your option) any later version.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU General Public License for more details.
 *
 * You should have received a copy of the GNU General Public License
 * along with this program.  If not, see <http://www.gnu.org/licenses/>.
 */

#pragma once

#include <gio/gio.h>
#include "nd-sink.h"
#include "wfd/wfd-server.h"

G_BEGIN_DECLS

#define ND_TYPE_WFD_MICE_SINK (nd_wfd_mice_sink_get_type ())
G_DECLARE_FINAL_TYPE (NdWFDMiceSink, nd_wfd_mice_sink, ND, WFD_MICE_SINK, GObject)

NdWFDMiceSink * nd_wfd_mice_sink_new (gchar * name,
                                      gchar * ip,
                                      gchar * p2p_mac,
                                      gint    interface);

GSocketClient *  nd_wfd_mice_sink_get_signalling_client (NdWFDMiceSink *sink);

void                 nd_wfd_mice_sink_set_details (NdWFDMiceSink       *sink,
                                                   const gchar         *hostname,
                                                   const gchar * const *txt_records);
const gchar         *nd_wfd_mice_sink_get_hostname (NdWFDMiceSink *sink);
const gchar * const *nd_wfd_mice_sink_get_txt_records (NdWFDMiceSink *sink);
WfdServer           *nd_wfd_mice_sink_get_server (NdWFDMiceSink *sink);

NdWFDMiceSink * nd_wfd_mice_sink_from_uri (gchar *uri);

G_END_DECLS
