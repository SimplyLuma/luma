---
type: fix
component: Filer
packages: [nautilus]
highlight: false
waits-for: org.gnome.Nautilus
---
Summary: Filer no longer stands still when a photo is selected
Details: Each time a photo was selected, Filer read all of it for the small picture in its bar and did nothing else until that was done. It now uses the photo's thumbnail.
