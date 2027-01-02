---
type: fix
component: Desktop
packages: [mutter, mutter-common, gnome-shell, gnome-shell-common]
highlight: false
---
Summary: Signing out with the screen off no longer ends in a crash
Details: When you signed out, or the session ended, while the screen was off, the desktop crashed on its way out and could report a problem. It now closes in order.
