---
type: fix
component: Displays
packages: [mutter, mutter-common]
highlight: false
---
Summary: Each display keeps its own scale
Details: A display now keeps its scale, refresh rate and rotation next to any other display. Before, plugging in a new monitor could put the built-in display back to 100%. A scale you keep in Settings is also always there after a restart.
