#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# The last hook. What the hooks before wrote into the system has no SELinux
# label, and with SELinux enforcing nobody but systemd may read it. The policy
# isn't loaded yet, so the system's own setfiles can set every label.
r=/sysroot
say() { echo "luma-labels: $*" > /dev/kmsg; }
chroot $r /usr/bin/env true || exit 0
[ -f $r/etc/selinux/targeted/contexts/files/file_contexts ] || { say "no policy in this system"; exit 0; }
c=/etc/selinux/targeted/contexts/files/file_contexts
mkdir -p $r/var/lib/luma-fold $r/var/lib/luma-tokay
cp /luma-phone/labels $r/var/lib/luma-fold/labels
{ chroot $r setfiles -F $c /etc
  [ ! -d $r/var/usrlocal/share/feedbackd ] || chroot $r setfiles -F $c /var/usrlocal/share/feedbackd
  chroot $r setfiles -F /var/lib/luma-fold/labels /var/lib/luma-fold /var/lib/luma-tokay
} > /run/luma-labels.log 2>&1 || say "$(tail -n 1 /run/luma-labels.log)"
say done
