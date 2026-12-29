---
type: fix
component: Filer
packages: [nautilus]
highlight: false
waits-for: org.gnome.Nautilus
---
Summary: Windows programs never open in Terminal
Details: A Windows program from a USB stick or an archive was treated as a program of this computer and only showed an error in Terminal. Filer now opens it like every other file.
