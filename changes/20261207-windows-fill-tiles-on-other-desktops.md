---
type: fix
component: Desktop
packages: [gtk4]
highlight: false
---
Summary: Windows fill their tiles on other desktops
Details: On a desktop Mod whose compositor places maximized and tiled windows edge to edge, apps now drop their frame and shadow in those states and fill the space, instead of being drawn shifted inside it. The Luma desktop keeps the frame on maximized and tiled windows as before.
