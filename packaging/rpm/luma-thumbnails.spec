# SPDX-License-Identifier: Apache-2.0
Name:           luma-thumbnails
Version:        0.1.0
Release:        1.luma.1%{?dist}
Summary:        Pictures of files for Filer and the Dock
License:        Apache-2.0
URL:            https://github.com/SimplyLuma/luma
Source0:        %{name}-%{version}.tar.gz
BuildRequires:  gcc
BuildRequires:  meson
BuildRequires:  pkgconfig(gio-unix-2.0)
BuildRequires:  pkgconfig(gnome-desktop-4)
BuildRequires:  pkgconfig(gdk-pixbuf-2.0)
BuildRequires:  systemd-rpm-macros
BuildRequires:  bubblewrap
BuildRequires:  dbus-daemon
BuildRequires:  procps-ng
BuildRequires:  python3-gobject-base
# The sandbox every thumbnailer runs in.
Requires:       bubblewrap
# One for each kind of file: images, documents, films and music, office files.
Recommends:     glycin-thumbnailer
Recommends:     papers-thumbnailer
Recommends:     gst-thumbnailers
Recommends:     libgsf

%description
org.projectluma.Thumbnails1 on the session bus. Makes the pictures of files
that Filer and the folders of the Dock show, in the session's own cache. It
starts with the first request and leaves when there is nothing to do. Each
picture is made in a sandbox without network or home folder, with a limit in
time and memory of its own.

%prep
%autosetup

%build
%meson
%meson_build

%install
%meson_install

%check
%meson_test

%files
%license LICENSE.md
%{_libexecdir}/luma-thumbnails
%{_userunitdir}/luma-thumbnails.service
%{_datadir}/dbus-1/services/org.projectluma.Thumbnails1.service

%changelog
* Sun Dec 27 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.1
- First release: a picture for each file, made in a sandbox of its own.
