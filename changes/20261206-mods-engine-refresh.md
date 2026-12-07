---
type: improvement
component: Mods
packages: [luma-mods]
highlight: false
---
Summary: Mods' file types, settings and services work right away
Details: When a Mod is added or removed, Luma rebuilds the file-type database, settings schemas, icon and font caches for what is installed, and every signed-in person's services pick up the change without signing out. Removing a Mod puts every cache back exactly as Luma shipped it. Luma also refuses Mods that carry access lists, hidden-folder markers or undeclared privileges on their files.
