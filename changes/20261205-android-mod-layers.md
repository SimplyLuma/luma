---
type: improvement
component: Android
packages: [luma-mods, luma-android-runtime, luma-android-images, waydroid, waydroid-selinux, lxc, lxc-libs, lxc-templates, lxcfs, libgbinder, libglibutil, python3-gbinder]
highlight: false
---
Summary: Android on Luma is now a built-in Mod
Details: Android's files live in their own system layers and its system images in a separate signed download, so it can later be removed and reinstalled as one piece. It stays on, and Android apps and their data keep working after the update.
