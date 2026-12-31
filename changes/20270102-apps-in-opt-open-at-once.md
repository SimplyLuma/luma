---
type: fix
component: Apps
packages: [luma-install-commands, luma-application-installer]
---
Summary: Newly installed apps appear at once
Details: Some apps installed with `sudo dnf install` from their maker's own software source were missing from the app list until a restart. They appear and open right away now.
