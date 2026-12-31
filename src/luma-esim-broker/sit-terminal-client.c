/* SPDX-License-Identifier: Apache-2.0 */
#include "sit-terminal-client.h"
#include <sys/socket.h>
#include <sys/stat.h>
#include <unistd.h>
#include <string.h>
#ifndef LUMA_ESIM_LIBEXECDIR
#define LUMA_ESIM_LIBEXECDIR "/usr/libexec"
#endif
struct LumaSitTransport { GSubprocess *proxy; gboolean terminal; };

gboolean luma_sit_transport_selected(void){
  /* sit-proxy listens there only while a SIT modem is driven. */
  return luma_sit_current_epoch()!=0;
}
guint64 luma_sit_current_epoch(void){
  struct stat st;
  if(lstat(LUMA_SIT_PATH "/0",&st)||!S_ISSOCK(st.st_mode))return 0;
  return ((guint64)st.st_ino<<32 ^ (guint64)st.st_ctim.tv_sec*1000000000u ^ (guint64)st.st_ctim.tv_nsec)|1;
}
static const gchar *sit_lpa_path(void){
  const gchar *p=g_getenv("LUMA_ESIM_SIT_LPA");
  return p&&g_path_is_absolute(p)?p:"/usr/bin/sit-lpa";
}
LumaSitTransport *luma_sit_transport_open(guint64 expected_epoch,guint64 *epoch,gint *lpac_fd,GError **error){
  int sv[2];const gchar *port=g_getenv("LUMA_ESIM_SIT_PORT");
  const gchar *argv[8];guint n=0;
  *lpac_fd=-1;*epoch=luma_sit_current_epoch();
  if(!*epoch||(expected_epoch&&expected_epoch!=*epoch)){
    g_set_error_literal(error,G_IO_ERROR,G_IO_ERROR_NOT_INITIALIZED,"The SIT modem link is not available or changed");
    return NULL;
  }
  if(!g_file_test(sit_lpa_path(),G_FILE_TEST_IS_EXECUTABLE)){
    g_set_error_literal(error,G_IO_ERROR,G_IO_ERROR_NOT_FOUND,"sit-lpa is not installed");return NULL;
  }
  if(socketpair(AF_UNIX,SOCK_SEQPACKET|SOCK_CLOEXEC,0,sv)){
    g_set_error_literal(error,G_IO_ERROR,G_IO_ERROR_FAILED,"Cannot create the eSIM channel socket");return NULL;
  }
  argv[n++]=sit_lpa_path();
  if(port&&(!g_strcmp0(port,"0")||!g_strcmp0(port,"1"))){argv[n++]="--port";argv[n++]=port;}
  argv[n++]="--lpac";argv[n++]=LUMA_ESIM_LIBEXECDIR "/luma-esim-sit-relay";argv[n++]="--";argv[n++]="relay";argv[n]=NULL;
  g_autoptr(GSubprocessLauncher) launch=g_subprocess_launcher_new(G_SUBPROCESS_FLAGS_STDOUT_SILENCE|G_SUBPROCESS_FLAGS_STDERR_SILENCE);
  char *env[]={"PATH=/usr/bin:/bin","LANG=C.UTF-8","HOME=/nonexistent",NULL};
  g_subprocess_launcher_set_environ(launch,env);
  g_subprocess_launcher_set_cwd(launch,"/");
  /* fd 3 survives sit-lpa's exec of the relay (inherited, not CLOEXEC). */
  g_subprocess_launcher_take_fd(launch,sv[1],3);
  GSubprocess *proxy=g_subprocess_launcher_spawnv(launch,argv,error);
  if(!proxy){close(sv[0]);return NULL;}
  LumaSitTransport *t=g_new0(LumaSitTransport,1);t->proxy=proxy;
  *lpac_fd=sv[0];
  return t;
}
static gboolean wait_exit(LumaSitTransport *t,gint seconds){
  /* GSubprocess reaps in GLib's worker thread; poll like the MM terminal proof. */
  gint64 deadline=g_get_monotonic_time()+seconds*G_USEC_PER_SEC;
  while(g_subprocess_get_identifier(t->proxy)){
    if(g_get_monotonic_time()>=deadline)return FALSE;
    g_usleep(50000);
  }
  return TRUE;
}
gboolean luma_sit_transport_wait_terminal(LumaSitTransport *t,GError **error){
  if(!t)return FALSE;
  if(t->terminal)return TRUE;
  if(!wait_exit(t,65)){
    g_set_error_literal(error,G_IO_ERROR,G_IO_ERROR_TIMED_OUT,"sit-lpa did not close the eSIM channel");return FALSE;
  }
  if(!g_subprocess_get_if_exited(t->proxy)||g_subprocess_get_exit_status(t->proxy)){
    g_set_error_literal(error,G_IO_ERROR,G_IO_ERROR_FAILED,"The SIT eSIM channel failed");return FALSE;
  }
  t->terminal=TRUE;return TRUE;
}
void luma_sit_transport_destroy(LumaSitTransport *t){
  if(!t)return;
  /* lpac's end is closed first, so the relay sees EOF and sit-lpa closes the
   * channel itself; force only a stuck helper. */
  if(!wait_exit(t,5)){g_subprocess_force_exit(t->proxy);g_subprocess_wait(t->proxy,NULL,NULL);}
  g_object_unref(t->proxy);g_free(t);
}
void luma_sit_card_reload(GDBusConnection *bus){
  const gchar *unit=g_getenv("LUMA_ESIM_SWITCH_UNIT");
  if(!unit||!g_str_has_suffix(unit,".service")||strlen(unit)>128||strchr(unit,'/'))return;
  g_dbus_connection_call(bus,"org.freedesktop.systemd1","/org/freedesktop/systemd1",
    "org.freedesktop.systemd1.Manager","StartUnit",g_variant_new("(ss)",unit,"replace"),
    G_VARIANT_TYPE("(o)"),G_DBUS_CALL_FLAGS_NO_AUTO_START,5000,NULL,NULL,NULL);
}
