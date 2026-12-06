---
type: security
component: Mods
packages: [luma-mods]
highlight: false
---
Summary: Mods can't change Luma's own folders
Details: Before a Mod is added, Luma checks that it keeps the owner and permissions of every folder Luma already has, brings no undeclared privileged or everyone-writable files, and ships no copies of caches Luma builds itself, such as the file-type database. A Mod that would break apps or the desktop this way is refused with the path that is wrong, and Depot refuses it before it is published.
