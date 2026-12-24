---
type: fix
component: System
packages: [luma-update]
---
Summary: Files no longer vanish when a startup step fails
Details: On some devices a failed step during startup could leave your files, settings and logs in a temporary place, so they seemed to be gone after the next start. Luma now always uses the right place, and keeps the files from such a start instead of removing them with a later update.
