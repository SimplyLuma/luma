---
type: fix
component: LumaUI
packages: [luma-developer-platform]
highlight: false
---
Summary: Apps open on the first try after the computer sat idle
Details: The prepared process that makes apps open fast keeps its display connection serviced while it waits. One whose connection was lost is replaced, and the app opens in a fresh process instead of failing to appear.
