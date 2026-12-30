# Display exclusions

A device profile can install its JSON as `/usr/share/luma/display-geometry.json`.
An owner override at `/etc/luma/display-geometry.json` takes precedence. Displays
without metadata keep their existing insets.

Schema 1 specifies one panel: its connector (optional), native pixel dimensions
and rectangular camera/corner exclusions. Schema 2 lists several panels under
`displays`, each with a required, unique connector and the same fields; use it
for devices with more than one built-in display, such as foldables:

```json
{"schema": 2, "displays": [
  {"connector": "DSI-1", "nativeWidth": 1080, "nativeHeight": 2424, "cutouts": []},
  {"connector": "DSI-2", "nativeWidth": 2076, "nativeHeight": 2152, "cutouts": []}
]}
```

A foldable's two panels also say which side of the hinge they are on:
`"panel": "inner"` and `"panel": "outer"`. The Shell then lights the one that
faces the person, following `/run/luma/posture` (`src/luma-fold-gate/`), in the
login screen too. Both panels keep the way the phone is held.

On every monitor change the Shell reads the primary display's connector and
transform from Mutter and selects the matching profile (a schema 1 profile
without a connector matches any built-in primary). A primary display with no
profile, or an external one, uses the normal insets until the next change
selects a profile again; no profile is discarded. The shared Shell projects them through Mutter's native
monitor transform. Corner exclusions move only affected status content; centered
exclusions do not add padding to the left clock. Full-screen surfaces fill the
panel while placing their header content clear of the exclusion.

The Titan profile uses a conservative 132 × 132 native-pixel top-left exclusion,
calibrated visually on the owner's device. It is not an exact hardware measurement.
Refine that profile independently of shared layout code.

The Pixel 9 Pro Fold profile (`google-comet.json`) describes both panels in
the coordinates Mutter reports with transform 0: the outer panel (DSI-1) as
1080 × 2424, the inner panel (DSI-2) upright as 2076 × 2152 (its panel
orientation is applied by Mutter). Camera openings and corner curves come from
the device's display outline: the outer camera is excluded as a 112 × 152
rectangle from the top edge, the inner camera together with its corner as
136 × 136 at the top right. The corners are continuous curves; each square
reaches past the curve's 45° point and clears status content whose top sits at
half the square's height.

The Pixel 8 Pro profile (`google-husky.json`) comes from the panel outline
and camera rectangle in the device's vendor overlay (`config_mainDisplayShape`,
`config_mainBuiltInDisplayCutoutRectApproximation`). Its 48 × 48 corner
squares pass each curve's 45° point and keep the on-screen keyboard's outer
keys clear of the bottom curves.
