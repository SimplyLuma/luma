# luma-reatoll-platform

Realme 6 Pro (reatoll) platform services, packaged as the noarch
luma-reatoll-platform RPM (packaging/rpm/luma-reatoll-platform.spec) for the
device repository.

- msm-firmware-loader, from postmarketOS (MIT): mounts the stock firmware
  partitions, including the dynamic vendor partition inside super (mapped
  by make-dynpart-mappings), and points the kernel firmware loader at the
  blobs, so the ADSP, CDSP, modem, venus, zap shader and touch firmware are
  read from the phone instead of shipped.
- The FastRPC udev rule and the systemd drop-ins that order the hexagonrpcd
  servers after the firmware loader.
- The enablement of rmtfs, tqftpserv, pd-mapper and the hexagonrpcd
  servers (the units come from their packages).

The Qualcomm userspace daemons pd-mapper and hexagonrpcd are built from
linux-msm sources (packaging/rpm/pd-mapper.spec, hexagonrpcd.spec);
tqftpserv is the shared luma-qcom-userspace package.
