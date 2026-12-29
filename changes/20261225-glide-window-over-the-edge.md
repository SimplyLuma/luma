---
type: fix
component: Glide
packages: [mutter, mutter-common]
highlight: false
---
Summary: A window moved over a Glide edge no longer sticks to the pointer
Details: When you moved a window to the edge of the screen and the pointer went on to your other device, the window was still attached to the pointer when you came back. Now it stays where you left it as soon as you let go of the button, on whichever device the pointer is.
