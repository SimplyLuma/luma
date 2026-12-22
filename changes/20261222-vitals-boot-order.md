---
type: fix
component: Power
packages: [luma-vitals, luma-vitals-power-guard]
highlight: false
---
Summary: The battery power saver starts every time, and apps that watch files no longer fail at sign-in
Details: The service that steps Performance down to Balanced on battery sometimes didn't start at boot. It now starts reliably. Signing in with several apps opening at once could exhaust the system's file-watching slots, so a background helper failed to start; there is now room for a full desktop.
