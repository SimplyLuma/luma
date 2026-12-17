# libfprint reatoll source recipe

SPDX-License-Identifier: Apache-2.0

The package uses the official libfprint v1.94.9 archive, not a committed
source tarball:

    https://gitlab.freedesktop.org/libfprint/libfprint/-/archive/v1.94.9/libfprint-v1.94.9.tar.gz
    SHA-256: 6398e7a28c91b3a16ff17e6a577c7a03692a5de509e8def817396f1120823ecf

0001-goodixqsee-driver.patch is the reviewed text patch from the
realme-6-pro-nura R4 driver state. Its SHA-256 is
96b9490d526d13249444d69c15f2f115a7395ca52835647fd9e5899ccba7e843.
It is not a postmarketOS patch. The changed-files manifest pins all 11
post-patch files; the manifest itself has SHA-256
4ba83f048fbfbcb89b3013633476e02a04ea2ba1bc1b3039532c43e956df6ea4.

Build on native Fedora 44 AArch64:

    scripts/packages/build-libfprint-reatoll.sh /tmp/libfprint-reatoll-build

For an offline build, set LIBFPRINT_SOURCE_ARCHIVE to a local copy of the
official archive. The script verifies the archive, applies the patch to an
independent source copy, checks the post-patch manifest, runs rpmbuild,
and verifies the resulting payload. It never accesses a phone or installs
the package. Binary identity with a different build host is not claimed.
