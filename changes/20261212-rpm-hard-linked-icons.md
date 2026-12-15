---
type: fix
component: Apps
packages: [luma-application-installer]
highlight: false
---
Summary: More .rpm apps install
Details: Some .rpm packages, RPM Fusion's Steam among them, were refused with "Packaged metadata exceeds its size limit" because they store the same icon under two names. They install now.
