---
type: improvement
component: Desktop
packages: [libadwaita]
highlight: false
---
Summary: Adwaita apps get the Luma title bar
Details: Apps built with libadwaita that do not use Luma's app kit, and older apps shown in an X11 frame, now draw the same window as Luma's own apps: rounded corners and shadow, a title row in the window's colour, the app's icon and name at the left, flat title-row buttons, and separate minimize, zoom and close buttons in place of the joined capsule. Inactive windows look the same as active ones, and in dark style an inactive X11 frame no longer turns light. An app without an installed launcher shows no name instead of its program name.
