---
type: security
component: Hop
packages: [luma-hop, luma-hop-auth, luma-connect-sync]
highlight: false
---
Summary: A Hop session ends when its device leaves your account
Details: Hop let in only your account's devices, but a Hop that was already open went on after you signed out of Luma Connect, signed in to another account, or removed one of the devices. Until it was closed, the other device could still see and control the screen. Those sessions now end at once, in both directions and also while one is still starting or the network is down. A computer Hop had unlocked locks again, and this device gets a new Hop key when its sign-in changes. Hop is off until you turn it on, and every new session needs the password, as before.
