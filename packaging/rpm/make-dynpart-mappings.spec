# SPDX-License-Identifier: Apache-2.0
# make-dynpart-mappings (flamingradian, the postmarketOS tool): maps the
# dynamic partitions inside the Android super partition with dm-linear, so
# msm-firmware-loader can mount the stock vendor partition.
%global debug_package %{nil}

Name:           make-dynpart-mappings
Version:        10.2.4
Release:        0.1.git%{?dist}
Summary:        Map dynamic partitions inside an Android super partition
License:        MIT
URL:            https://gitlab.com/flamingradian/make-dynpart-mappings
Source0:        make-dynpart-mappings.tar
BuildRequires:  gcc
BuildRequires:  make
BuildRequires:  pkgconfig(blkid)
BuildRequires:  pkgconfig(devmapper)
BuildRequires:  pkgconfig(libmd)

%description
A command-line tool that uses the device mapper to make block devices based
on the dynamic partitions described by an Android super partition.

%prep
%setup -q -n make-dynpart-mappings

%build
%make_build

%install
install -D -m 0755 make-dynpart-mappings %{buildroot}/usr/bin/make-dynpart-mappings

%files
/usr/bin/make-dynpart-mappings

%changelog
* Sat Dec 05 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 10.2.4-0.1.git
- Built from the postmarketOS tool for the reatoll device repository
