---
type: fix
component: Displays
packages: [mutter, mutter-common]
highlight: false
---
Summary: The desktop always comes back when a display setup is refused
Details: If the screen setup is refused, for example while an external monitor connects and drops again at sign-in, the desktop now waits for the connection to settle and tries again a few times. If the setup is still refused, it falls back to a setup that works, starting with the built-in screen, and adds the other displays back. Switching to a text console and back also brings the desktop back. Before, the screen could stay frozen until the computer slept and woke.
