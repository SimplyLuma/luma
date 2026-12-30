/* SPDX-License-Identifier: Apache-2.0
 *
 * After this the program can read and write the fds it has, use memory and end. Pictures from the other
 * device are decoded in here.
 */
#define _GNU_SOURCE
#include "view.h"

#include <errno.h>
#include <fcntl.h>
#include <linux/landlock.h>
#include <linux/sched.h>
#include <seccomp.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/syscall.h>
#include <unistd.h>

static bool
no_files (void)
{
  struct landlock_ruleset_attr rules = { 0 };
  int fd, abi = (int) syscall (SYS_landlock_create_ruleset, NULL, 0, LANDLOCK_CREATE_RULESET_VERSION);

  /* Seccomp below refuses the same; a kernel without Landlock is no reason to give up. */
  if (abi < 1)
    return true;
  rules.handled_access_fs = (LANDLOCK_ACCESS_FS_MAKE_SYM << 1) - 1;
#ifdef LANDLOCK_ACCESS_NET_CONNECT_TCP
  if (abi >= 4)
    rules.handled_access_net = LANDLOCK_ACCESS_NET_BIND_TCP | LANDLOCK_ACCESS_NET_CONNECT_TCP;
#endif
  fd = (int) syscall (SYS_landlock_create_ruleset, &rules, sizeof rules, 0);
  if (fd < 0)
    return false;
  if (syscall (SYS_landlock_restrict_self, fd, 0))
    return false;
  close (fd);
  return true;
}

bool
sandbox_enter (void)
{
  static const int allowed[] = {
    SCMP_SYS (read), SCMP_SYS (readv), SCMP_SYS (write), SCMP_SYS (writev), SCMP_SYS (close), SCMP_SYS (dup),
    SCMP_SYS (sendmsg), SCMP_SYS (recvmsg), SCMP_SYS (sendto), SCMP_SYS (recvfrom), SCMP_SYS (poll), SCMP_SYS (ppoll),
    SCMP_SYS (fstat), SCMP_SYS (newfstatat), SCMP_SYS (lseek), SCMP_SYS (ftruncate), SCMP_SYS (memfd_create),
    SCMP_SYS (munmap), SCMP_SYS (mremap), SCMP_SYS (madvise), SCMP_SYS (brk), SCMP_SYS (futex), SCMP_SYS (futex_wait),
    SCMP_SYS (futex_wake), SCMP_SYS (sched_yield), SCMP_SYS (sched_getaffinity), SCMP_SYS (set_robust_list), SCMP_SYS (rseq),
    SCMP_SYS (clock_gettime), SCMP_SYS (clock_nanosleep), SCMP_SYS (gettimeofday), SCMP_SYS (getrandom), SCMP_SYS (getpid),
    SCMP_SYS (gettid), SCMP_SYS (rt_sigreturn), SCMP_SYS (rt_sigprocmask), SCMP_SYS (rt_sigaction), SCMP_SYS (sigaltstack),
    SCMP_SYS (restart_syscall), SCMP_SYS (exit), SCMP_SYS (exit_group), SCMP_SYS (tgkill),
  };
  struct rlimit none = { 0, 0 }, files = { 256, 256 };
  scmp_filter_ctx filter;
  bool fine;

  if (prctl (PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) || prctl (PR_SET_DUMPABLE, 0, 0, 0, 0) || setrlimit (RLIMIT_CORE, &none) ||
      setrlimit (RLIMIT_NOFILE, &files) || !no_files ())
    return false;
  filter = seccomp_init (view.trace ? SCMP_ACT_TRAP : SCMP_ACT_KILL_PROCESS);
  if (!filter)
    return false;
  fine = !seccomp_attr_set (filter, SCMP_FLTATR_CTL_TSYNC, 1);
  for (size_t i = 0; i < sizeof allowed / sizeof *allowed; i++)
    {
      int result = seccomp_rule_add (filter, SCMP_ACT_ALLOW, allowed[i], 0);

      /* Not every CPU has every call. */
      fine &= !result || result == -EDOM;
    }
  /* Memory is never executable. */
  fine &= !seccomp_rule_add (filter, SCMP_ACT_ALLOW, SCMP_SYS (mmap), 1, SCMP_A2 (SCMP_CMP_MASKED_EQ, PROT_EXEC, 0));
  fine &= !seccomp_rule_add (filter, SCMP_ACT_ALLOW, SCMP_SYS (mprotect), 1, SCMP_A2 (SCMP_CMP_MASKED_EQ, PROT_EXEC, 0));
  fine &= !seccomp_rule_add (filter, SCMP_ACT_ALLOW, SCMP_SYS (fcntl), 1, SCMP_A1 (SCMP_CMP_EQ, F_GETFL));
  fine &= !seccomp_rule_add (filter, SCMP_ACT_ALLOW, SCMP_SYS (fcntl), 1, SCMP_A1 (SCMP_CMP_EQ, F_SETFD));
  fine &= !seccomp_rule_add (filter, SCMP_ACT_ALLOW, SCMP_SYS (fcntl), 1, SCMP_A1 (SCMP_CMP_EQ, F_DUPFD_CLOEXEC));
  fine &= !seccomp_rule_add (filter, SCMP_ACT_ALLOW, SCMP_SYS (fcntl), 1, SCMP_A1 (SCMP_CMP_EQ, F_ADD_SEALS));
  fine &= !seccomp_rule_add (filter, SCMP_ACT_ALLOW, SCMP_SYS (fcntl), 1, SCMP_A1 (SCMP_CMP_EQ, F_GET_SEALS));
  /* glibc asks before it writes to stderr or takes a lock; the answer may be no. */
  fine &= !seccomp_rule_add (filter, SCMP_ACT_ERRNO (ENOTTY), SCMP_SYS (ioctl), 0);
  fine &= !seccomp_rule_add (filter, SCMP_ACT_ERRNO (ENOSYS), SCMP_SYS (clone3), 0);
  fine &= !seccomp_rule_add (filter, SCMP_ACT_ERRNO (EACCES), SCMP_SYS (openat), 0);
  fine = fine && !seccomp_load (filter);
  seccomp_release (filter);
  return fine;
}
