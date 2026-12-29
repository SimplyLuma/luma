---
type: fix
component: Settings
packages: [gnome-control-center, gnome-control-center-filesystem]
highlight: false
---
Summary: Settings opens the page you click after a search
Details: After a search, Settings could keep showing the results, or an older page, and a message meant for developers. It now always opens the page you asked for last, the search field empties with it, and when something can't be changed Settings says so in plain words.
