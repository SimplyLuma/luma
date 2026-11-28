#pragma once

#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wdeprecated-declarations"
#include <gst/rtsp-server/rtsp-client.h>
#pragma GCC diagnostic pop
#include "wfd-params.h"

G_BEGIN_DECLS

#define WFD_TYPE_CLIENT (wfd_client_get_type ())
#define WFD_CLIENT_GET_CLASS(obj)    (G_TYPE_INSTANCE_GET_CLASS ((obj), WFD_TYPE_CLIENT, WfdClientClass))

G_DECLARE_FINAL_TYPE (WfdClient, wfd_client, WFD, CLIENT, GstRTSPClient)

WfdClient * wfd_client_new (void);
void wfd_client_query_support (WfdClient *self);
void wfd_client_trigger_method (WfdClient   *self,
                                const gchar *method);

/* Luma additions */
typedef enum {
  WFD_STREAM_AUDIO_NONE,
  WFD_STREAM_AUDIO_AAC,
  WFD_STREAM_AUDIO_LPCM,
} WfdStreamAudio;

typedef struct
{
  gint           width;
  gint           height;
  gint           refresh_rate;
  gboolean       high_profile;
  WfdStreamAudio audio;
} WfdStreamFormat;

void       wfd_client_set_wait_for_start (WfdClient *self,
                                          gboolean   wait_for_start);
WfdParams *wfd_client_get_params (WfdClient *self);
gboolean   wfd_client_start_stream (WfdClient             *self,
                                    const WfdStreamFormat *format);
gboolean   wfd_client_update_stream (WfdClient             *self,
                                     const WfdStreamFormat *format);
gboolean   wfd_client_is_wfd (WfdClient *self);
gint64     wfd_client_get_last_response_time (WfdClient *self);


G_END_DECLS
