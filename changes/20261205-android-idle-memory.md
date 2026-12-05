---
type: improvement
component: Android
packages: [luma-android-runtime]
---
Summary: Android gives its memory back when you stop using it
Details: Android used to keep running for the rest of the sign-in once it had started, and its helper services ran even when Android never started. Android now stops 15 minutes after its last window closes and its sound stops, unless an app you installed is running a foreground service (navigation, a download, a messenger's connection) or media is playing, and its helpers start only when Android is used. It starts again when you open an Android app.
