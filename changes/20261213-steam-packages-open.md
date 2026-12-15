---
type: fix
component: Apps
packages: [luma-application-installer]
highlight: true
---
Summary: Steam opens from its .deb and .rpm packages
Details: Steam installed from a package file reaches its sign-in window; it used to stop before showing one. A Steam .deb installed earlier gets its missing 32-bit libraries by itself, in the background or when you open it, and keeps its data. Programs of one app can signal each other on the app's own bus. A game controller plugged in while an app from a package is open is noticed.
