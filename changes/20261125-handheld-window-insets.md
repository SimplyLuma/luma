---
type: fix
component: Desktop
packages: [mutter, gnome-shell, luma-developer-platform]
highlight: false
---
Summary: Apps no longer draw under the clock in Tablet and Phone modes
Details: Apps that don't make room for the status bar and the home bar themselves now sit between them in Tablet and Phone modes. Luma apps, which make that room themselves, still use the whole screen, and games and videos that go full screen still cover it.
