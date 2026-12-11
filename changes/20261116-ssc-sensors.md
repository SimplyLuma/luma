---
type: improvement
component: Sensors
packages: [iio-sensor-proxy, libssc]
---
Summary: The sensor service is built with Qualcomm Sensor Core support
Details: The sensor service now includes support for the Qualcomm Sensor Core, the processor that Snapdragon phones read their ambient light, compass, motion and proximity sensors through. On a POCO X3 NFC the service now reports ambient light and the compass with no further setup, and the accelerometer and proximity sensor once the phone's device package adds a udev rule that enables them. Other devices are unchanged.
