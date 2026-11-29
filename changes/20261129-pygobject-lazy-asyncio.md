---
type: improvement
component: System
packages: [python3-gobject, python3-gobject-base]
---
Summary: Background services use less memory
Details: Luma's Python services no longer load Python's asynchronous I/O library unless they use it, saving a few megabytes in each and starting them faster.
