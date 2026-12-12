---
type: security
component: Apps
packages: [luma-application-installer]
highlight: false
---
Summary: A folder you give one app stays with that app
Details: When two apps from .deb, .rpm or AppImage files were open and one was given a folder the other was not allowed to use, the other could see it too. Each app now only sees the folders it was given.
