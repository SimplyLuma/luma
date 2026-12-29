/* SPDX-License-Identifier: LGPL-2.1-or-later
 * The Vulkan drivers GTK loads for the GPUs of a made-up machine.
 * cc -I<empty config.h> gpu-drivers.c $(pkg-config --cflags --libs glib-2.0)
 */
#include "gdkgpudrivers.c"
#include <glib/gstdio.h>

static char *root;

static void
add_node (const char *node, const char *driver)
{
  char *device = g_strdup_printf ("%s/sys/class/drm/%s/device", root, node);
  char *link = g_build_filename (device, "driver", NULL);
  char *target = g_strdup_printf ("../../../bus/drivers/%s", driver);
  char *dri = g_build_filename (root, "dev/dri", NULL), *file = g_build_filename (dri, node, NULL);

  g_assert_cmpint (g_mkdir_with_parents (device, 0700), ==, 0);
  g_assert_cmpint (g_mkdir_with_parents (dri, 0700), ==, 0);
  if (driver) g_assert_cmpint (symlink (target, link), ==, 0);
  g_assert_true (g_file_set_contents (file, "", 0, NULL));
  g_free (file); g_free (dri); g_free (target); g_free (link); g_free (device);
}

/* MACHINE: "node=driver ..." and "+name" for another file in /dev. */
static void
check (const char *machine, GdkGpus gpus, const char * const *want)
{
  char **words = g_strsplit (machine, " ", -1), *sys, *dev, *list, *command;

  root = g_dir_make_tmp ("gpus-XXXXXX", NULL);
  dev = g_build_filename (root, "dev", NULL); sys = g_build_filename (root, "sys", NULL);
  g_assert_cmpint (g_mkdir_with_parents (dev, 0700), ==, 0);
  for (guint i = 0; words[i]; i++)
    if (words[i][0] == '+')
      {
        char *file = g_build_filename (dev, words[i] + 1, NULL);
        g_assert_true (g_file_set_contents (file, "", 0, NULL)); g_free (file);
      }
    else if (words[i][0])
      {
        char **pair = g_strsplit (words[i], "=", 2);
        add_node (pair[0], pair[1]); g_strfreev (pair);
      }
  g_assert_cmpint (gdk_gpu_drivers_find (sys, dev, &list), ==, gpus);
  g_test_message ("%s -> %s", machine, list ? list : "(all or none)");
  g_assert_true ((list != NULL) == (want != NULL));
  for (guint i = 0; want && want[i]; i++) g_assert_nonnull (strstr (list, want[i]));
  command = g_strdup_printf ("rm -rf '%s'", root); g_spawn_command_line_sync (command, NULL, NULL, NULL, NULL);
  g_free (command); g_free (list); g_free (sys); g_free (dev); g_free (root); g_strfreev (words);
}
#define W(...) (const char * const []) { __VA_ARGS__, NULL }

static void one (void)
{
  check ("card0=i915 renderD128=i915", GDK_GPUS_KNOWN, W ("intel_*"));
  check ("renderD128=xe", GDK_GPUS_KNOWN, W ("intel_*"));
  check ("renderD128=amdgpu", GDK_GPUS_KNOWN, W ("radeon_*"));
  check ("renderD128=panthor", GDK_GPUS_KNOWN, W ("panfrost_*"));
  check ("renderD128=msm_dpu", GDK_GPUS_KNOWN, W ("freedreno_*"));
}
static void two (void)
{
  check ("renderD128=i915 renderD129=nvidia +nvidiactl", GDK_GPUS_KNOWN, W ("intel_*", "nvidia_*"));
  check ("renderD128=amdgpu renderD129=amdgpu", GDK_GPUS_KNOWN, W ("radeon_*"));
  check ("renderD128=i915 renderD129=nouveau", GDK_GPUS_KNOWN, W ("intel_*", "nouveau_*"));
}
static void none (void)
{
  check ("", GDK_GPUS_NONE, NULL);
  check ("card0=simple-framebuffer", GDK_GPUS_NONE, NULL);
}
static void unsure (void)
{
  check ("renderD128=somegpu", GDK_GPUS_UNKNOWN, NULL);
  check ("renderD128=i915 renderD129=somegpu", GDK_GPUS_UNKNOWN, NULL);
  check ("renderD128=somegpu renderD129=i915", GDK_GPUS_UNKNOWN, NULL);
  check ("renderD128", GDK_GPUS_UNKNOWN, NULL);
  check ("renderD128=i915 +nvidiactl", GDK_GPUS_UNKNOWN, NULL);
  check ("+dxg", GDK_GPUS_UNKNOWN, NULL);
  check ("+mali0", GDK_GPUS_UNKNOWN, NULL);
  /* Its device can not be asked here: every driver. */
  check ("renderD128=virtio-pci", GDK_GPUS_UNKNOWN, NULL);
}

int main (int argc, char **argv)
{
  g_test_init (&argc, &argv, NULL);
  g_test_add_func ("/gpus/one", one);
  g_test_add_func ("/gpus/two", two);
  g_test_add_func ("/gpus/none", none);
  g_test_add_func ("/gpus/unsure", unsure);
  return g_test_run ();
}
