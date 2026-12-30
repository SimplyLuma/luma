---
type: fix
component: Apps
packages: [libadwaita, luma-developer-platform, prairie-core-apps]
waits-for: org.projectluma.Notes
---
Summary: Typing goes on when a window changes size
Details: Making a window wider, narrower, tiled or maximized could take the cursor out of the text, and what you typed next was lost. The cursor now stays where it is, in Notes and in every other app. Narrowing Notes while you write keeps the note open.
