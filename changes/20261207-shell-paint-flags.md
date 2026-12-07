---
type: fix
component: Shell
packages: [gnome-shell, mutter]
highlight: false
---
Summary: Screen-sharing controls stop filling the system log
Details: The screen-sharing pill and Capture's controls logged an error on every frame while shown. They now tell a screen capture from the screen without one.
