// SPDX-License-Identifier: Apache-2.0
//
// /usr/libexec/luma-approvals: Python (the luma_approvals package) embedded in a program of its own.
//
// Luma's services know a trusted caller by the file it runs (/proc/PID/exe, compared by inode with the root-owned
// file at its path) and the bus name it owns, never by its arguments. A script run by /usr/bin/python3 would be
// any Python program to them; this program is the file the approver identity names
// (/usr/lib/luma-os/session-shells.d/luma-approvals.conf), so it is checked exactly as GNOME Shell is.
//
// The interpreter is isolated: no PYTHON* variables, no user site directory, no current directory or script
// directory on sys.path. It runs `-m luma_approvals` from the system's own site-packages.
#define PY_SSIZE_T_CLEAN
#include <Python.h>

int
main (int argc, char **argv)
{
  PyStatus status;
  PyConfig config;

  PyConfig_InitIsolatedConfig (&config);
  status = PyConfig_SetBytesArgv (&config, argc, argv);
  if (PyStatus_Exception (status))
    goto fail;
  status = PyConfig_SetString (&config, &config.run_module, L"luma_approvals");
  if (PyStatus_Exception (status))
    goto fail;
  status = Py_InitializeFromConfig (&config);
  if (PyStatus_Exception (status))
    goto fail;
  PyConfig_Clear (&config);
  return Py_RunMain ();

fail:
  PyConfig_Clear (&config);
  if (PyStatus_IsExit (status))
    return status.exitcode;
  Py_ExitStatusException (status);
}
