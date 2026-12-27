---
type: fix
component: Updates
packages: [luma-update, luma-boot-theme]
highlight: false
---
Summary: An update that couldn't start is held back
Details: On computers without a separate /boot partition, Luma now checks that the startup menu will find an update before it prepares one. It corrects what is missing. If it can't, it keeps the version you have and tells you.
