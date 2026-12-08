# SPDX-License-Identifier: Apache-2.0
#
# Stock GNOME for the GNOME desktop Mod (config/mods/gnome): Fedora 44's gtk4, libadwaita, mutter,
# gnome-shell, nautilus, gnome-control-center and xdg-desktop-portal-gnome, built from Fedora's source RPMs with Fedora's own patches
# and none of Luma's, under their own prefix. Built only by scripts/packages/build-gnome-stack.sh, which
# passes the staged tree (stage), the licences of the seven sources (stack_license) and the private sonames
# (private_sonames, a regex alternation).
#
# Nothing outside /usr/lib/luma-mod-gnome: no other package can resolve to these libraries (no provides),
# and the stack's own sonames are never required from the base.

%global prefix /usr/lib/luma-mod-gnome
%global __provides_exclude_from ^%{prefix}/
%global __requires_exclude ^(%{private_sonames})\\.so
%global debug_package %{nil}
%global _build_id_links none
%global __os_install_post %{nil}

Name:           luma-mod-gnome-stack
Version:        50.6
Release:        1.luma.1%{?dist}
Summary:        Stock GNOME Shell, mutter, GTK 4, libadwaita, Files, Settings and portal dialogs for the GNOME Mod
License:        %{stack_license}
URL:            https://www.gnome.org/

%description
GNOME as Fedora 44 ships it, without Luma's changes, under %{prefix}: GNOME Shell and mutter, GTK 4 and
libadwaita, Files (nautilus), Settings (gnome-control-center) and the portal dialogs
(xdg-desktop-portal-gnome). Used only by the GNOME desktop Mod's
session; the base system's GNOME (Prairie) is not touched.

%install
mkdir -p %{buildroot}%{prefix}
cp -a %{stage}%{prefix}/. %{buildroot}%{prefix}/
# Modes as Fedora ships them, whatever the build directory's: directories 0755, nothing writable but by root.
find %{buildroot}%{prefix} -type d -exec chmod 0755 {} +
find %{buildroot}%{prefix} -type f -exec chmod u+rw,go+r,go-w {} +

%files
%defattr(-,root,root,0755)
%{prefix}/
