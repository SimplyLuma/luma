---
type: fix
component: Desktop
packages: [gnome-shell, gnome-shell-common]
---
Summary: Camera and microphone asks reach apps without a window
Details: An app without a window, or one in the background, could not ask to use the camera or microphone. It now gets the ask, which names the app.
