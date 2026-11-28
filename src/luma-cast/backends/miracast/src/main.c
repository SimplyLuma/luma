/* SPDX-License-Identifier: GPL-3.0-or-later
 * SPDX-FileCopyrightText: 2026 Project Luma contributors
 *
 * luma-cast-miracast: the Luma Cast backend for Miracast (Wi-Fi Direct) and
 * Miracast over Infrastructure (MS-MICE). Without arguments it serves
 * org.projectluma.Cast1.Backend.Miracast on the session bus; --list and
 * --cast use the same code without the luma-cast core.
 *
 * Built on the Wi-Fi Display stack of GNOME Network Displays (GPL-3.0-or-later),
 * see gnd/README.md.
 */
#define G_LOG_DOMAIN "LumaCastMiracast"

#include <locale.h>
#include <stdlib.h>
#include <gst/gst.h>

#include "gnome-network-displays-config.h"
#include "lc-cli.h"
#include "lc-service.h"

static void
setup_debug (void)
{
  const gchar *debug = g_getenv ("LUMA_CAST_DEBUG");
  const gchar *current;
  g_autofree gchar *domains = NULL;

  if (g_strcmp0 (debug, "1") != 0)
    return;

  current = g_getenv ("G_MESSAGES_DEBUG");
  domains = g_strdup_printf ("%s%sLumaCastMiracast Gnd", current ? current : "", current ? " " : "");
  g_setenv ("G_MESSAGES_DEBUG", domains, TRUE);

  if (!g_getenv ("GST_DEBUG"))
    g_setenv ("GST_DEBUG",
              "2,rtspclient:5,rtspmedia:4,rtspstream:4,rtspserver:4,rtspsessionpool:4,"
              "mpegtsmux:4,h264parse:3,appsrc:3,pipewiresrc:4,rtpbin:3",
              TRUE);
  if (!g_getenv ("GST_DEBUG_NO_COLOR"))
    g_setenv ("GST_DEBUG_NO_COLOR", "1", TRUE);
}

int
main (int argc, char *argv[])
{
  g_autoptr(GOptionContext) context = NULL;
  g_autoptr(GError) error = NULL;
  LcCliOptions opts = { 0 };
  gboolean version = FALSE;
  int status;
  GOptionEntry entries[] = {
    { "list", 0, 0, G_OPTION_ARG_NONE, &opts.list, "Print receivers as JSON lines, then exit", NULL },
    { "seconds", 0, 0, G_OPTION_ARG_INT, &opts.seconds, "With --list: how long to look (default 15). With --cast: stop after N seconds of streaming", "N" },
    { "no-wifi-direct", 0, 0, G_OPTION_ARG_NONE, &opts.no_wifi_direct, "Do not scan for Wi-Fi Direct receivers", NULL },
    { "cast", 0, 0, G_OPTION_ARG_STRING, &opts.cast, "Cast to this endpoint id (from --list)", "ENDPOINT" },
    { "lcf1-socket", 0, 0, G_OPTION_ARG_FILENAME, &opts.lcf1_socket, "Listen here for an LCF1 encoded stream (for example from luma_cast_backend.source --connect)", "PATH" },
    { "pipewire-node", 0, 0, G_OPTION_ARG_INT, &opts.pipewire_node, "Cast this PipeWire video node (object.serial) instead", "SERIAL" },
    { "pipewire-audio-node", 0, 0, G_OPTION_ARG_INT, &opts.pipewire_audio_node, "PipeWire audio node (object.serial)", "SERIAL" },
    { "pipewire-remote", 0, 0, G_OPTION_ARG_FILENAME, &opts.pipewire_remote, "PipeWire socket (default $XDG_RUNTIME_DIR/pipewire-0)", "PATH" },
    { "size", 0, 0, G_OPTION_ARG_STRING, &opts.size, "Video size the source sends (default 1920x1080)", "WxH" },
    { "fps", 0, 0, G_OPTION_ARG_INT, &opts.fps, "Frame rate the source sends (default 30)", "N" },
    { "profile", 0, 0, G_OPTION_ARG_STRING, &opts.profile, "H.264 profile the source sends (constrained-baseline or high)", "PROFILE" },
    { "audio", 0, 0, G_OPTION_ARG_STRING, &opts.audio, "Sound in the LCF1 stream: aac or pcm", "CODEC" },
    { "pin-mode", 0, 0, G_OPTION_ARG_STRING, &opts.pin_mode, "Wi-Fi Direct pairing: auto, pbc, enter (type the receiver's code) or show (Luma shows a code)", "MODE" },
    { "sender-name", 0, 0, G_OPTION_ARG_STRING, &opts.sender_name, "Name the receiver may show (MS-MICE)", "NAME" },
    { "discover-seconds", 0, 0, G_OPTION_ARG_INT, &opts.discover_seconds, "With --cast: how long to look for the endpoint (default 30)", "N" },
    { "signal-source-keyframes", 0, 0, G_OPTION_ARG_NONE, &opts.signal_source, "Send SIGUSR1 to the LCF1 source process when a keyframe is requested", NULL },
    { "stats", 0, 0, G_OPTION_ARG_NONE, &opts.print_stats, "Print Stats events", NULL },
    { "version", 0, 0, G_OPTION_ARG_NONE, &version, "Print the version", NULL },
    { NULL }
  };

  setlocale (LC_ALL, "");
  setup_debug ();
  /* stdout carries JSON lines in CLI mode; every log line goes to stderr
   * (the journal, under systemd). */
  g_log_writer_default_set_use_stderr (TRUE);

  context = g_option_context_new (NULL);
  g_option_context_set_summary (context,
    "Luma Cast backend for Miracast (Wi-Fi Direct) and MS-MICE receivers.\n"
    "Without options it serves org.projectluma.Cast1.Backend.Miracast.\n"
    "Set LUMA_CAST_DEBUG=1 for debug logs of this backend, RTSP and the muxer.");
  g_option_context_add_main_entries (context, entries, NULL);
  g_option_context_add_group (context, gst_init_get_option_group ());
  if (!g_option_context_parse (context, &argc, &argv, &error))
    {
      g_printerr ("luma-cast-miracast: %s\n", error->message);
      return 1;
    }

  if (version)
    {
      g_print ("luma-cast-miracast %s\n", PACKAGE_VERSION);
      return 0;
    }

  gst_init (&argc, &argv);

  if (opts.list || opts.cast)
    status = lc_cli_run (&opts);
  else
    status = lc_service_run ();

  return status;
}
