---
type: improvement
component: Desktop
packages: [gtk4, luma-shell-state]
highlight: false
---
Summary: GTK apps get the Luma title bar
Details: Apps built with GTK 4 that do not use Luma's app kit now draw the same window as Luma's own apps: rounded corners and shadow, a title row in the window's own colour, the app's icon and name at the left, and separate minimize, zoom and close buttons. Maximized and tiled windows keep their corners and shadow. An app without an installed launcher shows no name instead of its program name.
