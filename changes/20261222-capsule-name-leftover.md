---
type: fix
component: Valet
packages: [luma-application-installer]
highlight: false
---
Summary: Apps open again after a sudden shutdown
Details: An app installed from a .deb or .rpm could refuse to open after the computer shut down while it was starting. Luma now clears what was left behind and opens it. Clicking an app twice quickly also opens it once, without an error.
