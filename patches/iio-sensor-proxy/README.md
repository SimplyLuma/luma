# iio-sensor-proxy

Fedora's iio-sensor-proxy, rebuilt by `scripts/packages/build-iio-sensor-proxy.sh`
from the SRPM pinned in `config/desktop/inputs.env` (desktop-components group
`iio-sensor-proxy`, both architectures). The SRPM is Fedora's 3.9-3 (built for
Fedora 45; Fedora 44 ships 3.8, which has no SSC code). The same script builds
libssc first (`packaging/rpm/libssc.spec`, tarball pinned in `inputs.env`) and
the group's output is both packages.

- Qualcomm SSC: Fedora builds with `-Dssc-support=disabled`. The spec patch
  turns it on and adds `BuildRequires: pkgconfig(libssc)`, so the daemon links
  `libssc.so.2` and carries the ssc-light, ssc-compass, ssc-accel and
  ssc-proximity drivers. Upstream's own udev rule enables ssc-light and
  ssc-compass on `fastrpc-adsp*`/`fastrpc-sdsp*`; ssc-accel and ssc-proximity
  are experimental and need `IIO_SENSOR_PROXY_TYPE` from a device package, as
  does permission to open the `fastrpc` node and the QRTR socket.

- `0001-poll-light-no-faster-than-default.patch`: the polled ambient light
  driver used the sensor's integration time as its polling interval. On a
  Fairphone 6 (STK36C61, 5.92 ms) that is 200 reads a second, each 0.69 ms of
  CPU on its I2C bus: 13-17% of a CPU whenever light is claimed. Integration
  times go down to 185 us, which polls in a busy loop. The patch keeps reading
  the integration time but never polls faster than `DEFAULT_POLL_TIME`
  (0.8 s). Luma-specific for now; drop it if upstream adopts a floor.
- `0000-luma-fedora-spec.patch`: adds the patch, the `luma.N` release and a
  `%check` running the upstream integration tests (`-Dtests=true`).
- `0002-buffered-vector-compass.patch`: opt-in, tilt-compensated magnetic
  heading using a labeled IIO magnetometer and the proxy-owned buffered
  accelerometer. The selected magnetometer must have
  `LUMA_COMPASS_MAGNETOMETER` set to its exact IIO label. Set
  `LUMA_COMPASS_ACCEL=1` on the matching accelerometer only when its
  mounted axes and CLOCK_BOOTTIME timestamps match the magnetic stream.
  Install the device-owned rule under `/usr/lib/udev/rules.d/` from the
  device integration, or under `/etc/udev/rules.d/` for a bench override.
  The kernel must expose both the label and timestamp scan elements.
  When absent, the optional `/etc/iio-sensor-proxy/compass-bias.conf`
  means no hard-iron correction. When present, it must contain exactly
  three whitespace-separated finite decimal numbers for X Y Z in gauss,
  already in the device frame after the mount matrix. Own the directory
  and file as root, modes 0755 and 0644. Recalibrate when changing
  the selected physical magnetometer.
