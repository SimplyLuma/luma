---
type: fix
component: Apps
packages: [luma-mods]
highlight: false
---
Summary: Android works where /var is a separate volume
Details: On a computer whose /var is a subvolume or partition of its own, the Android images were stored where the running system couldn't see them, and "Delete app data" left the data in place.
