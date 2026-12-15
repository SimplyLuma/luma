---
type: fix
component: Apps
packages: [luma-application-installer]
---
Summary: A folder or drive you give a Flatpak stays given
Details: Access you give an app with Settings, luma-appctl or flatpak override is no longer taken away again. A folder the app's own package asks for can be turned off too. Only keys, saved passwords, browser profiles, other apps' data, what runs at sign-in and Luma's own records stay closed, and a notification says so. Apps that can use drives now find the ones fstab mounts anywhere, and luma-appctl can give an app a folder or a drive.
