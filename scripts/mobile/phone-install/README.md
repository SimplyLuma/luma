# Boot images for the phone installer

`tokay-helper-root.sh OUT HELPER` makes the initramfs of the helper image: the
helper program, `phones/tokay` and nothing else.

`tokay-luma-root.sh IN OUT FIRST_START` turns the initramfs of a Pixel 9 test
image into the one that is installed: without Google's firmware, without test
keys, and with the slot step (`src/luma-phone-helper`). It stops when a file in
OUT has the digest of a file on the list of any known Android version.

Both are embedded into the kernel by the Pixel 9 build script. The helper is
only ever started with `fastboot boot`.

`USB_FUNCTIONFS` (the old g_ffs gadget, not `USB_CONFIGFS_F_FS`) must be off in
both: built in, it keeps FunctionFS for itself.

Other kernel options of the installed image that differ from the test image:
`BRCMFMAC=m`,
`MFD_CS40L50_I2C=m`, `INPUT_CS40L50_VIBRA=m`. Both drivers ask for their
firmware when they start, and it is on the root file system now.
