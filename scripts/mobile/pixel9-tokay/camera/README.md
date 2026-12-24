# Pixel 9 camera bring-up

`tokay_cam.c` loads into the running tokay kernel. It reads back the camera
PMIC, powers the sensors in the vendor device tree's order, reads their IDs
and counts selfie frames. Loading it powers nothing; commands go to
`/sys/kernel/debug/tokay-cam/cmd`:

    pmic | set | up SENSOR STEPS | down SENSOR | id SENSOR | dump SENSOR
    stream selfie MS | off          (SENSOR: selfie, main, wide)

Power-up is refused until the PMIC selectors read back as the vendor
voltages. EEPROM, OIS and actuator addresses are never used.

Build against the source and config of the running kernel: `modules_prepare`,
then `make M=...`.

`patches/linux-zumapro/tokay-camera` applies on tokay-arm5 plus
"net: wwan: s5xxx: let user space stop the CP from waking the system". Add
after the other config edits: `--enable MEDIA_SUPPORT --enable
MEDIA_SUPPORT_FILTER --enable MEDIA_CAMERA_SUPPORT --enable
MEDIA_PLATFORM_SUPPORT --enable LUMA_CAMERA_CORE`.
