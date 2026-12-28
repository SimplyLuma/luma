---
type: improvement
component: Apps
packages: [luma-developer-platform]
highlight: false
waits-for: org.projectluma.Weather
---
Summary: Luma’s apps open sooner
Details: Every start loaded the foundations of an app twice, and asked the system the same question again. An app now loads them once and asks once per version.
