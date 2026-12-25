---
type: fix
component: Phone
packages: [luma-vitals, luma-vitals-charger]
---
Summary: A charger boot no longer powers off before the power-supply stack is up
Details: On a charger boot (androidboot.mode=charger) the pmic-glink power-supply stack can take tens of seconds to initialise, during which the battery reports no capacity and every USB/Mains supply reads offline even though a charger is present. luma-charger treated that as the charger being unplugged and powered off after ten seconds; the bootloader then started another charger boot, looping until the stack finally came up. It now waits for the charger firmware to report the battery before acting on an "unplugged" reading, for five minutes at most, so a phone whose charger firmware never answers still powers off when it is unplugged. The power key still starts a full boot at any time. Observed on a Fairphone 6+ (Snapdragon 7s Gen 4, same SM7635/milos silicon as the Fairphone 6), where the slower stack init made the loop reproducible on install.
