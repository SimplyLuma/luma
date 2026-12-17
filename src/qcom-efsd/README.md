# qcom-efsd (daemon)

The root helper daemon from the qcom-efs-browser project, tag v1.4.9:
<https://github.com/catxeon/qcom-efs-browser>. Speaks DIAG (the EFS2
subsystem) to the modem over the QRTR bus and exposes a line-delimited
JSON API on the abstract @qcom_efsd socket with an SO_PEERCRED uid check;
only the uid passed with -uid may connect. BSD-3-Clause, see LICENSE and
NOTICE. This directory carries only the daemon sources (daemon/src in the
upstream tree); the Android app is not shipped.
