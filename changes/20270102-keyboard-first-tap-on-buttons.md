---
type: fix
component: Shell
packages: [gnome-shell, gnome-shell-common]
---
Summary: One tap presses a button while the keyboard is open
Details: With the on-screen keyboard open, the first tap on a button only closed the keyboard, and it took a second one to press it. This was so in the first setup and in every app with a button below a text field. The first tap presses the button now, and the keyboard closes by itself.
