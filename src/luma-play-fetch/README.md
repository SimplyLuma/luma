# luma-play-fetch

Puts Google Play services, the Play Store and Google Messages into the RCS
Android instance (ADR-056 §7). Luma never carries or mirrors these apps.

`bootstrap` reads a Google-published Pixel factory image and checks it against
Google's published SHA-256. It copies out only:

- Play services (from the `com.google.android.gmssystem` APEX on newer images),
- the Play Store,
- Google Messages,
- Google Services Framework,
- the privapp, sysconfig and preinstalled-package entries for those four packages.

Each APK must carry its pinned Google signer (`pins.json`) and run on the instance's SDK level.
The output is an overlay tree for the instance (`product/`, `system_ext/`), plus `PROVENANCE.json`.
After that, the Play Store inside the instance keeps the apps current from Google.

The tool never calls Google's Play APIs, so it never presents itself as the Play
Store or as any other app.

    luma-play-fetch bootstrap --image comet-…-factory-….zip --sha256 <Google's value> \
        --source https://dl.google.com/… --sdk 36 --out rcs-overlay [--work DIR] \
        [--system-ext-image stock-system_ext.img --system-ext-source "tokay slot b, read-only"]

Google Services Framework is built per Android release. If the factory image is
newer than the instance, pass `--system-ext-image` with a system_ext image of the
instance's release, such as a read-only copy of the device's own stock slot.

Requires debugfs (e2fsprogs) and fsck.erofs (erofs-utils). Root is not needed.
Exits 1 and lists the problems when any check fails.

`apkcert.py` reads the signer certificates from an APK's v3 or v2 signing block.

## What may never ship

Anything extracted from a Google image stays on the device it was fetched for. No Luma build, OS image,
Depot item, CI artifact or upload (R2 or anywhere else) may contain a file this tool produces. For a shipping
device, Google's apps reach the device from Google, per user, on that user's own device. The `--image` path
on a build server is for lab tests on Nick's own phones only.
