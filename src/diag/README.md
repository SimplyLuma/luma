## DIAG

### Luma local modifications

Vendored from upstream `andersson/diag` (snapshot `23c12c1`, 2026-07-09;
`router/peripheral-qrtr.c` was verified byte-identical to upstream master
before the modification below).

- **H4/QRTR dci_cmd_fd drain** (`router/peripheral-qrtr.c`): upstream publishes
  `dci_cmd_fd` as the per-peripheral DCI service instance but never registers a
  read watch for it, so kernel nameservice notifications (DEL_CLIENT/BYE)
  accumulate in the socket receive queue until it fills and every notification
  send to it fails with -ENOSPC in the kernel nameservice. Luma adds
  `qrtr_dci_cmd_recv()` and registers it with `watch_add_readfd()` for every
  peripheral. DCI payload consumption is still not implemented (as upstream);
  packets are drained and discarded. Regression tests: `tests/test_dci_drain.c`
  (run via `tests/run-tests.sh`, wired into `packaging/rpm/diag.spec` %check).

**DIAG** implements routing of diagnostics related messages between host and
various subsystems.

### USB Gadget

Ensure that your kernel is built with **CONFIG_CONFIGFS_FS** and **CONFIG_USB_CONFIGFS_F_FS** and that configfs is mounted in ```/sys/kernel/config```.

    G1="/sys/kernel/config/usb_gadget/g1"
    
    mkdir $G1
    mkdir $G1/strings/0x409
    mkdir $G1/functions/ffs.diag
    mkdir $G1/configs/c.1
    mkdir $G1/configs/c.1/strings/0x409
    
    echo 0xVID > $G1/idVendor
    echo 0xPID > $G1/idProduct
    echo SERIAL > $G1/strings/0x409/serialnumber
    echo MANUFACTURER > $G1/strings/0x409/manufacturer
    echo PRODUCT > $G1/strings/0x409/product
    echo "diag_dun" > $G1/configs/c.1/strings/0x409/configuration
    ln -s $G1/functions/ffs.diag $G1/configs/c.1
    
    mkdir /dev/ffs-diag
    mount -t functionfs diag /dev/ffs-diag
    
    diag-router &
    
    sleep 1
    
    echo 6a00000.dwc3 > $G1/UDC
