---
type: fix
component: Nearby
packages: [luma-nearby-hand]
highlight: false
---
Summary: Beam stays at the stricter choice you made for it
Details: When a choice for Nearby couldn’t reach Beam at once, it could still arrive later and replace a stricter one you had made for Beam in the meantime. Apps in a sandbox can use Nearby to send, but can’t change who can send to you.
