---
type: fix
component: Filer
packages: [nautilus]
highlight: false
waits-for: org.gnome.Nautilus
---
Summary: Filer no longer closes by itself after a quick double click
Details: Opening a folder with a very quick double click, or while the computer was busy, could make Filer close by itself some time later. That is fixed.
