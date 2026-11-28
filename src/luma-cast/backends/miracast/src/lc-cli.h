/* SPDX-License-Identifier: GPL-3.0-or-later
 * SPDX-FileCopyrightText: 2026 Project Luma contributors
 */
#pragma once

#include <glib.h>

G_BEGIN_DECLS

typedef struct
{
  gboolean  list;
  gchar    *cast;
  gchar    *lcf1_socket;
  gint      pipewire_node;
  gint      pipewire_audio_node;
  gchar    *pipewire_remote;
  gchar    *pin_mode;
  gchar    *size;
  gint      fps;
  gchar    *profile;
  gchar    *audio;
  gchar    *sender_name;
  gint      seconds;
  gint      discover_seconds;
  gboolean  no_wifi_direct;
  gboolean  signal_source;
  gboolean  print_stats;
} LcCliOptions;

int lc_cli_run (LcCliOptions *options);

G_END_DECLS
