---
type: fix
component: Updates
packages: [luma-update, luma-os-remote]
---
Summary: Failed updates also roll back without a separate /boot partition
Details: On phones and computers where /boot is part of the main partition, an update that could not start was tried again at every restart. After three tries the previous version now starts and stays. If the power goes while an update is being prepared at shutdown, the computer keeps the version it was running.
