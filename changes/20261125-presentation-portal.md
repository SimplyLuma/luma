---
type: fix
component: Apps
packages: [luma-portal, luma-developer-platform]
highlight: false
---
Summary: Sandboxed apps now follow Tablet and Mobile mode
Details: Apps installed from Depot in a sandbox now learn when the desktop is in Tablet or Mobile mode and how tall the status and gesture bars are, so they lay out around them like built-in apps. They get this through the system's settings service and need no extra permission.
