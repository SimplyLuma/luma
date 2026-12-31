// SPDX-License-Identifier: Apache-2.0
// Preloaded by run.sh with WM_USER_UNIT=1: the Shell of a session is a systemd
// user service, and only then does Mutter start Xwayland on demand and outlive it.
#include <errno.h>
#include <string.h>
#include <sys/types.h>
int
sd_pid_get_user_unit (pid_t pid, char **unit)
{
  if (pid != 0)
    return -ENODATA;
  if (unit)
    *unit = strdup ("org.gnome.Shell@user.service");
  return 0;
}
