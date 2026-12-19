# SPDX-License-Identifier: Apache-2.0
# protobuf-c built into the reatoll device kit: libssc links against it
# and the shared Luma nightly image does not carry it (pre-adoption the
# kit must be self-contained: there is no network until it applies).
Name:           protobuf-c
Version:        1.5.2
Release:        1.luma.1%{?dist}
Summary:        C bindings for Google's Protocol Buffers
License:        BSD-2-Clause
URL:            https://github.com/protobuf-c/protobuf-c
Source0:        %{name}-%{version}.tar.gz

BuildRequires:  autoconf
BuildRequires:  automake
BuildRequires:  gcc
BuildRequires:  libtool
BuildRequires:  make

%description
Protocol Buffers C bindings, built for the reatoll device kit so that
libssc can talk to the Qualcomm Sensor Core.

%prep
%setup -q -n %{name}-%{version}

%build
[ -f configure ] || autoreconf -if
%configure --disable-static
%make_build

%install
%make_install
find %{buildroot} -name '*.la' -delete

%check
test -f %{buildroot}%{_libdir}/libprotobuf-c.so.1
test -x %{buildroot}%{_bindir}/protoc-gen-c

%files
%license LICENSE
%{_libdir}/libprotobuf-c.so.*
%{_libdir}/libprotobuf-c.so
%{_bindir}/protoc-c
%{_bindir}/protoc-gen-c
%{_includedir}/protobuf-c/
%{_includedir}/google/protobuf-c/
%{_libdir}/pkgconfig/libprotobuf-c.pc

%changelog
* Sat Dec 05 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 1.5.2-1.luma.1
- Built into the reatoll device kit for libssc
