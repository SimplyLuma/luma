---
type: fix
component: Lock screen
packages: [gnome-shell]
highlight: false
---
Summary: The lock screen no longer gets stuck after your password
Details: If you locked the screen again right after unlocking it, it sometimes kept waiting after you typed your password. If a check is interrupted, the lock screen now starts a new one by itself. On an older version, if the password field ever keeps spinning, press Ctrl+Alt+F1 and sign in again. Your apps stay open.
