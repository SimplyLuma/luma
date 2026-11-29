---
type: fix
component: Desktop
packages: [gnome-shell, gnome-shell-common, mutter, mutter-common]
---
Summary: Turning off a TV or display no longer ends the session
Details: When the only display went away, for example a TV switched off or set to another input, the desktop could crash and leave the login screen. It now keeps running and lays everything out again when the display comes back.
