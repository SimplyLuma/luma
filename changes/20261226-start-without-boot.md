---
type: fix
component: System
packages: [luma-boot-theme]
highlight: false
---
Summary: Luma starts when it has no separate /boot partition
Details: New installations are right from the start. Did you install Luma without a /boot partition before and correct the startup menu by hand? Then run this before you restart into this update: sudo unshare -m sh -c 'mount -o remount,rw /sysroot; ostree config set sysroot.bootprefix true'. If you have already restarted, press E in the startup menu, type /boot right after ($root) in the lines that begin with linux and initrd, and press Ctrl+X. Luma corrects the rest.
