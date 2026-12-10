# Surface Pro 12-inch: motion sensors

Status: diagnosed, blocked on the sensor description files. No accelerometer
reaches Linux today, so iio-sensor-proxy reports `HasAccelerometer=false`.

## What the hardware is

Measured on a Surface Pro 12-inch (`microsoft,surface-pro-12in`, X1P42100),
kernel 7.3.0-1.luma.surface12, all read-only and without root:

- IIO: only `spmi-adc5-gen3` (PMIC ADC). No HID sensor hub: the two HID
  devices are the ELAN touch/pen panel (I2C-HID) and the SAM keyboard
  collection (`0019:045E:0CC6`, vendor pages only, no usage page 0x20).
- SAM (`surface_aggregator`) exposes hub, RTC, temperature, keyboard HID and
  the tablet-mode switch. No sensor function.
- The motion sensors sit behind the ADSP's Snapdragon Sensor Core (SSC):
  - `qcadsp8380.mbn` carries SSC drivers and registry groups for an
    ST LSM6DSO accelerometer/gyroscope (`lsm6dso_0.accel.config`,
    `lsm6dso_0_platform.placement`, `.orient`, `.fac_cal`) and a MEMSIC
    MMC56x3x magnetometer.
  - The ADSP runs; `qrtr-lookup` shows service 400 (Snapdragon Sensor Core)
    on node 5.
  - `scripts/devices/ssc-probe.py` (SUID lookups and attribute requests, no
    sensor enabled): the SSC answers. An empty lookup returns the SUID sensor
    and 12 built-in ones (DAE datalog, camera, `client_sensor`,
    `device_mode`, `wifi_svc`, `wwan`, `wwan_stream`); timer, resampler,
    async_com_port and remote_proc_state answer by name. `accel`, `gyro`, `mag`,
    `ambient_light`, `proximity`, `device_orient` and `registry` all return
    zero sensors.
  - `adsps.jsn` declares the `msm/adsp/sensor_pd` protection domain. PDR
    reports only `charger_pd` and `audio_pd` coming up; the sensors PD is never
    started. `/dev/fastrpc-adsp` exists, but nothing attaches to it.

So the physical sensor drivers live in the ADSP sensors PD, and that PD only
starts when the host attaches to it over FastRPC and serves its files: the SSC
registry, `sns_reg_config` and the per-sensor JSON descriptions that give the
bus, address, interrupt and mounting. On Windows the Qualcomm sensor driver
does this. Linux has `hexagonrpcd -s`, which serves the same tree.

## What is missing

1. The sensor description files. They came with Windows, which is no longer on
   this Surface (the whole disk is Luma). The only source left is Microsoft's
   driver package for this model, `SurfacePro_12in_1st_Edition_Win11_26100_26.094.42936.0.msi`
   (download id 108199, 507.6 MB). Redistributing them is not allowed; a device
   script has to extract them from the owner's copy at install time, like the
   firmware in `/etc/luma/device-firmware`.
2. Userspace that Fedora does not ship: `hexagonrpcd` (linux-msm/hexagonrpc),
   `libssc` and iio-sensor-proxy built with `-Dssc-support=true`.

Nobody has published working SSC sensors on an X1 laptop yet. On the Dell XPS
13 9345 (X1E80100), hexagonrpcd plus the Windows JSON files were not enough, and
the accelerometers were brought up by bit-banging the SSC I2C buses with
`i2c-gpio` and the in-kernel ST driver instead (upstream DT patch, reviewers
split on it). The sensors-PD path is the right one; the `i2c-gpio` path is a
proven fallback that takes the buses away from the ADSP.

## Two ways forward, decided by the description files

Both need the LSM6DSO's bus, address, interrupt GPIO and orientation from the
Windows files. Nothing here is inferred without them.

A. Sensors PD (preferred, no kernel change):
   package `hexagonrpc` and `libssc`, enable SSC in iio-sensor-proxy on aarch64,
   and ship a Surface device-package unit that runs `hexagonrpcd -f
   /dev/fastrpc-adsp -d adsp -s -R /etc/luma/device-firmware/sensors` once the
   owner's files are in place. Proof: `ssc-probe.py` lists an `accel` sensor,
   then `monitor-sensor` shows orientation changes.

B. `i2c-gpio` fallback (kernel-surface-pro12 only):
   if the files show an I2C bus on SSC QUP pins and A cannot start the PD, add
   an `i2c-gpio` bus and an `st,lsm6dso` node with its interrupt and
   `mount-matrix` to the Surface device tree. iio-sensor-proxy's IIO backend
   then works unchanged.

## Next step

Download the MSI above on luma-build (not on the Surface), list the Qualcomm
sensor driver package inside it, and read the LSM6DSO JSON. That decides A or
B and gives every value the device tree or registry needs.
