---
type: improvement
component: Depot
packages: [luma-application-installer]
highlight: false
---
Summary: Background app updates use less memory
Details: The six-hourly app update no longer loads Depot's catalogue, pages and images behind the scenes. It checks installed apps, applies their updates and finishes in seconds, using about half the memory it did.
