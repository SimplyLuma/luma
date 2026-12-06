// SPDX-License-Identifier: Apache-2.0
// meta_wayland_app_id_from_cgroup() (patches/mutter 0058): the application
// ID a host client gets from its systemd unit. Built by run.sh.
#include <glib.h>

#include "wayland/meta-wayland-client-unit.h"

#define USER "/user.slice/user-1000.slice/user@1000.service"

static const struct
{
  const char *cgroup;
  const char *app_id;
} cases[] = {
  /* Scopes, as before 0058. */
  { USER "/app.slice/app-gnome-org.gnome.Calculator-4242.scope", "org.gnome.Calculator" },
  { USER "/app.slice/app-gnome-org.example.My\\x2dApp-17.scope", "org.example.My-App" },
  { USER "/app.slice/vte-spawn-0f1e2d3c.scope", NULL },
  { "/user.slice/user-1000.slice/session-2.scope", NULL },
  /* User services. */
  { USER "/app.slice/prairie-phone-daemon.service", "prairie-phone-daemon" },
  { USER "/session.slice/prairie-phone-daemon.service", "prairie-phone-daemon" },
  { USER "/app.slice/prairie\\x2dphone.service", "prairie-phone" },
  { USER "/app.slice/worker@3.service", "worker" },
  { USER "/app.slice/app-gnome-org.gnome.Maps@a1b2c3.service", "org.gnome.Maps" },
  { USER "/app.slice/app-org.gnome.Maps.service", "org.gnome.Maps" },
  { USER "/app.slice/app-gnome-org.example.My\\x2dApp@9.service", "org.example.My-App" },
  { USER "/app.slice/dbus-:1.2-org.gnome.Nautilus@0.service", "org.gnome.Nautilus" },
  { USER "/app.slice/dbus-:1.2.service", NULL },
  { USER "/app.slice/@1.service", NULL },
  /* Not a user service. */
  { "/system.slice/prairie-phone-daemon.service", NULL },
  { "/user.slice/user-1000.slice/user@1000.service", NULL },
  { USER "/init.scope", NULL },
  { "/", NULL },
  { "", NULL },
  { NULL, NULL },
};

int
main (void)
{
  unsigned int i;
  int failures = 0;

  for (i = 0; i < G_N_ELEMENTS (cases); i++)
    {
      g_autofree char *app_id = meta_wayland_app_id_from_cgroup (cases[i].cgroup);
      gboolean ok = g_strcmp0 (app_id, cases[i].app_id) == 0;

      g_print ("%s %s -> %s\n", ok ? "PASS" : "FAIL",
               cases[i].cgroup ? cases[i].cgroup : "(null)",
               app_id ? app_id : "(null)");
      if (!ok)
        failures++;
    }

  return failures;
}
