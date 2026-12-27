---
type: improvement
component: Apps
packages: [gtk4]
highlight: false
---
Summary: Apps draw their first picture sooner
Details: Drawing an app's icon in its own window took up to a tenth of a second at each start, because its shadows were computed at 50 times the size shown. They are now computed at the size you see. Lists with many app icons gain the most.
