---
type: fix
component: TV
packages: [gdm, luma-keyring]
highlight: false
---
Summary: TVs start without login or password prompts
Details: A TV whose Shell was slow to start could show the computer's login screen first, and saved passwords that no longer opened asked for a password a remote can't type. A TV now goes straight to its home, and starts a fresh set of saved passwords that opens by itself when the old set can't be opened.
