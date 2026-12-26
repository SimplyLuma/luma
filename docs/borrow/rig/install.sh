#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# For test machines only: lays the Shell files of patches 0446 and 0447 over the installed Shell without a package. Beside this
# file: ui/ (the changed js/ui files of the patched source), theme/luma-borrow.css and luma-hop-viewer (borrow/hop-drag).
# In a Luma VM, as root: the Shell's part of borrow (patches 0446 and 0447) and Hop's viewer. Then sign in again.
# undo: install.sh undo
# a plain restart of gdm starts the new session before the old one is gone, with the old environment
again() { systemctl stop gdm; systemctl stop 'user@*.service'; for i in $(seq 30); do pgrep -x gnome-shell >/dev/null || break; sleep 1; done; sleep 3; systemctl start gdm; }
# Hop's window keeps the old file mounted: it ends first, and a mount that is still held goes when the last user does
free() { pkill -x luma-hop-viewer || true; sleep 1; while mountpoint -q /usr/libexec/luma-hop-viewer; do umount -l /usr/libexec/luma-hop-viewer || break; done; }
set -e; H=$(cd "$(dirname "$0")"; pwd); D=/var/lib/borrow-shell
free
if [ "$1" = undo ]; then rm -rf $D /etc/environment.d/90-borrow-shell.conf; again; exit; fi
rm -rf $D; mkdir -p $D /etc/environment.d; cp -r $H/ui $H/theme $D/; install -m 755 $H/luma-hop-viewer $D/luma-hop-viewer; chmod -R a+rX $D; restorecon -RF $D; chcon -t bin_t $D/luma-hop-viewer
echo "G_RESOURCE_OVERLAYS=/org/gnome/shell/theme=$D/theme:/org/gnome/shell/ui=$D/ui" > /etc/environment.d/90-borrow-shell.conf
mount --bind $D/luma-hop-viewer /usr/libexec/luma-hop-viewer   # again after a restart
again; echo "installed on $(rpm -q gnome-shell)"
