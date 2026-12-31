---
type: fix
component: Desktop
packages: [mutter, mutter-common, gnome-shell-extension-tiling-shell]
highlight: false
---
Summary: A monitor with an unsteady connection no longer freezes the desktop
Details: When a monitor connected and dropped out several times within seconds, the desktop could stop responding, and some open apps could close. The desktop now keeps running and the apps stay open. Windows stay where they are until the connection is steady, and then go back to their places.
