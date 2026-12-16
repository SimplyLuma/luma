---
type: fix
component: Desktop
packages: [gnome-shell, luma-vitals]
highlight: false
---
Summary: The app in front stays open when memory runs out
Details: Memory protection could not see which app you were using, so an app you had left untouched for a few minutes, such as a long document, could be closed to free memory. It now knows, and closes only apps you are not using.
