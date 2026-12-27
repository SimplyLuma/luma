---
type: improvement
component: Apps
packages: [gtk4]
highlight: false
---
Summary: Apps load only the graphics driver your computer uses
Details: Each app opened the drivers of a dozen graphics families at every start. It now asks the system which graphics are there, also after you plug in another. In a virtual machine without graphics acceleration, windows appear sooner and use less memory.
