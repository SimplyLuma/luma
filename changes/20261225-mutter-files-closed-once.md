---
type: fix
component: Desktop
packages: [mutter, mutter-common]
highlight: false
---
Summary: Reading the clipboard no longer puts the desktop's open files at risk
Details: Each time the desktop read the clipboard, and each time a connection from another device ended, it closed the same file twice. In rare cases that could close a file another part of the desktop had just opened. Each file is now closed once.
