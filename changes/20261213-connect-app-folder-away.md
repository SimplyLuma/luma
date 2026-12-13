---
type: fix
component: Luma Connect
packages: [luma-connect-sync]
highlight: false
---
Summary: An app folder that was away no longer brings old files back
Details: When an app's folder was missing or empty for a moment (a reinstall, or a disk that wasn't connected), Luma Connect could take that for deletions, and then send the folder's old files over newer ones from another device. Now nothing is deleted for it, and what comes back is compared with what was last synced: the newer file is used, and when both devices changed one, the other is kept as a version. Passwords, Wi-Fi networks and sign-ins inside apps follow the same rule.
