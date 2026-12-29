# A dock with more apps than fit

Run `run-native.sh` in the disposable native Shell fixture described by
`../status-polish/run-native.sh`. The fixture uses private settings and app data,
synthetic entries and a real GTK probe app, and sends real pointer events.

With 33 pinned apps, on 1440 px: wheel, horizontal wheel (applied once, against a
native ScrollView) and smooth scrolling, the last app pressed after it has come
into view. An open app that isn't pinned stays in sight at the end while the
pinned ones scroll, and nothing moves under the pointer. A pinned app that comes
to the front is scrolled to, once. So is one the keyboard reaches.

With fewer: the icons and folders get smaller together until all of them fit, not
under the pointer, back again when an app closes, and the work area stays the
same.

With little room, five apps, music and animations: as what stands beside the dock
grows, the music island is there or gone, and never comes and goes.

Sizes and offsets are in `result.json`. This component test does not qualify a
whole OS, physical input hardware or performance.
