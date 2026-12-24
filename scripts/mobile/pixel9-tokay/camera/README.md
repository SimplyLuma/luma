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

`0003` to `0009` are the V4L2 driver of the selfie sensor, its supplies (S2MPG15
GPIOs and LDO12, SLG51002; the RT6160 driver is upstream), the clock pads and
the device tree. Also enable `GPIO_S2MPG14`, and as modules `VIDEO_S5K3J1`,
`REGULATOR_SLG51002`, `REGULATOR_RT6160`.

The sensor driver contains no register table: the table is not public and is
loaded as firmware (`s5k3j1-3840x2736.bin`, format in the driver), to be made
on the phone from its own vendor partition.

`patches/libcamera-tokay` applies on libcamera 0.7.2. Everything is
compile- or review-tested only. The capture driver is not included yet.
