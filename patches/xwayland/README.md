# Xwayland

Fedora's xorg-x11-server-Xwayland with one change. When Fedora publishes a new release, move the pins in `scripts/packages/build-xwayland.sh`, `config/desktop/inputs.env` and `config/desktop/packages.txt` to it.

`0001-xwayland-Let-a-client-make-the-root-window-larger-than.patch`: RRSetScreenSize makes the root window larger than the outputs instead of being ignored. Mutter (`patches/mutter/0078`) uses it for windows that draw at a scale of their own, because the X server confines the pointer to the root window. Without such a window nothing changes.
