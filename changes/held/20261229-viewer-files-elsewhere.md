---
type: fix
component: Viewer
packages: [luma-viewer]
highlight: false
waits-for: org.projectluma.Viewer
---
Summary: Opening photos in Viewer no longer stutters
Details: Opening one photo after another stays smooth, also when the photos are on another device or a slow drive. A file whose device is off is no longer shown as moved or deleted.
