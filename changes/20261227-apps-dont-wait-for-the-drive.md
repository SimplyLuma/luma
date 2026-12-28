---
type: improvement
component: Apps
packages: [luma-application-installer]
highlight: false
---
Summary: Luma’s apps don’t wait for a busy drive
Details: At each start, an app of Luma’s asked whether its older data had been brought along, and the answer went to the drive before the app could go on. On a busy drive that held it up for seconds. An answer that is known isn’t written again.
