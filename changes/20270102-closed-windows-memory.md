---
type: fix
component: Desktop
packages: [mutter, mutter-common]
highlight: false
---
Summary: Closed windows no longer stay in memory
Details: The desktop could keep the last picture of a closed window for as long as its app was running. With Android apps that added up to hundreds of megabytes. The memory is free again as soon as the window is closed.
