# Lean gate

Measures what a nightly takes to start and what it costs while nobody touches it, the same way every time, and fails
when a figure is over `config/os/lean-budget.json` or clearly worse than the last nightly's.

    lean-gate.py measure --ssh "ssh -i KEY -p PORT root@127.0.0.1" --out now.json     # 5 restarts, 5 idle minutes: about 30 min
    lean-gate.py check now.json --base last.json

The guest is the installed nightly with automatic sign-in, setup done, never used otherwise. Same machine every time:

    qemu-system-x86_64 -M q35,accel=kvm -cpu host -smp 2 -m 4096 \
      -drive file=DISK,if=virtio,format=qcow2,cache=none,aio=native,discard=unmap,throttling.bps-read=262144000,throttling.bps-write=125829120,throttling.iops-read=8000,throttling.iops-write=4000 \
      -netdev user,id=n,restrict=on,hostfwd=tcp:127.0.0.1:PORT-:22 -device virtio-net-pci,netdev=n -device virtio-vga,xres=1920,yres=1080 -display none ...

Nothing else heavy may run on the host meanwhile. A budget that is broken is a bug of that nightly; a change that wins
lowers its budget in the same pull request.
