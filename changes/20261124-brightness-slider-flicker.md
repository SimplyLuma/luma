---
type: fix
component: Shell
packages: [gnome-shell, gnome-shell-common]
highlight: false
---
Summary: Brightness slider no longer flickers with automatic brightness
Details: Dragging the brightness slider with Automatic Screen Brightness on made the screen jump between the slider position and a brighter level. The shell now ignores the backlight values it wrote itself when they are reported back.
