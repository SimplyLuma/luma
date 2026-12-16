---
type: fix
component: Desktop
packages: [mutter, mutter-common, gnome-shell-extension-tiling-shell]
highlight: false
---
Summary: Apps no longer open frozen on their first picture
Details: An app whose window cannot be as small as its tile, such as a game launcher with a large minimum width, could open showing only its first picture and stop drawing until it was moved or resized. Windows now take the smallest size they can in their tile and keep drawing.
