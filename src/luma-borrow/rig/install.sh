#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# In a VM, as root: the packages under test over a Luma image, in a /usr that stays over a restart, and a person who
# signs in by himself but has a password.
W=/var/w
( touch /usr/.t 2>/dev/null || ostree admin unlock --hotfix >/dev/null 2>&1; touch /usr/.t && rm /usr/.t ) || { echo "no writable /usr"; exit 1; }
(cd /tmp; rpm -U --force --nodeps --replacefiles $W/rpm/*.rpm 2>&1 | grep -v "^$" | tail -n 5); rpm -qa mutter gnome-shell "luma-connect-sync" luma-borrow luma-hop luma-hop-viewer gnome-control-center turbojpeg | sort | tr "\n" " "; echo
getent group luma-borrow; stat -c "%n %a %G %g" /usr/libexec/luma-borrowd
systemctl stop luma-hop-auth.service 2>/dev/null
[ ! -d $W/files ] || cp -r --remove-destination $W/files/. / || exit 1
[ ! -d $W/files ] || { systemd-sysusers /usr/lib/sysusers.d/luma-borrow.conf; chown root:luma-borrow /usr/libexec/luma-borrowd; chmod 2755 /usr/libexec/luma-borrowd; }
ldconfig; glib-compile-schemas /usr/share/glib-2.0/schemas 2>/dev/null
restorecon -RF /usr/lib64/mutter-18 /usr/lib64/libmutter-18* /usr/bin/mutter /usr/bin/gnome-shell /usr/share/gnome-shell /usr/lib64/gnome-shell /usr/libexec/luma-borrow* /usr/lib/systemd/user /usr/lib/python3*/site-packages/luma_* 2>/dev/null
mkdir -p /usr/share/gnome-shell/extensions/borrow-rig@luma; cp $W/ext/* /usr/share/gnome-shell/extensions/borrow-rig@luma/
u=$(getent passwd 1000 | cut -d: -f1)
[ -z "$u" ] || [ "$u" = tester ] || { systemctl stop gdm; loginctl terminate-user "$u" 2>/dev/null; sleep 2; userdel -rf "$u" 2>/dev/null; }
id tester >/dev/null 2>&1 || useradd -m -u 1000 -G wheel tester
echo 'tester:rig pass 1' | chpasswd
mkdir -p ~tester/.local/share/applications
for n in One Two Three Four; do printf '[Desktop Entry]\nType=Application\nName=Rig %s\nExec=true\n' $n > ~tester/.local/share/applications/org.projectluma.Rig$n.desktop; done
# He signs in without a password, so nothing opens his keyring: one without a password is open, as a real person's is.
mkdir -p ~tester/.local/share/keyrings; [ -f ~tester/.local/share/keyrings/rig ] || { rm -f ~tester/.local/share/keyrings/*
  printf '[keyring]\ndisplay-name=login\nctime=0\nmtime=0\nlock-on-idle=false\nlock-after=false\n' > ~tester/.local/share/keyrings/login.keyring
  printf login > ~tester/.local/share/keyrings/default; touch ~tester/.local/share/keyrings/rig; }
chown -R tester: ~tester/.local
mkdir -p ~tester/.config; echo yes > ~tester/.config/gnome-initial-setup-done; chown -R tester: ~tester/.config
printf '[daemon]\nAutomaticLoginEnable=True\nAutomaticLogin=tester\n' > /etc/gdm/custom.conf
systemctl daemon-reload; systemctl --no-reload --global preset luma-borrow-login.service 2>/dev/null
systemctl restart accounts-daemon; systemctl start luma-hop-auth.socket; systemctl restart gdm
for _ in $(seq 60); do loginctl list-sessions --no-legend | grep -q "tester.*seat0" && [ -S /run/user/1000/wayland-0 ] && break; sleep 1; done; sleep 4
runuser -u tester -- env DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus gnome-extensions enable borrow-rig@luma
echo "$(hostname): $(ls -l /usr/libexec/luma-borrowd | cut -c1-40) $(getenforce); luma-borrowd $(systemctl --user -M tester@ is-active luma-borrowd.service)"
