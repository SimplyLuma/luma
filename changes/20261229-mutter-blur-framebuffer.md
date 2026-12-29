---
type: fix
component: Desktop
packages: [mutter, mutter-common]
highlight: false
---
Summary: The desktop no longer crashes when it can't blur a shadow
Details: Soft shadows need a little graphics memory of their own. When the graphics driver refused it, the desktop crashed. Now that shadow is drawn sharp instead.
