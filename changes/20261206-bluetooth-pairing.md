---
type: fix
component: Bluetooth
packages: [gnome-shell, gnome-control-center]
highlight: false
---
Summary: Bluetooth pairing works from Settings and Quick Options
Details: Pairing a nearby device no longer fails with "AlreadyExists" or "Operation already in progress" in Settings, tapping a nearby device in Quick Options pairs it instead of doing nothing, and Settings no longer reports an error when Bluetooth is turned back on.
