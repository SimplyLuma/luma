# SPDX-License-Identifier: Apache-2.0
"""The USB cable between two virtual machines: Linux carries USB over a network
connection (usbip). `phone_end` lends the phone's USB controller to whoever
connects, `computer_end` plugs what answers into the computer's port."""
import fcntl, glob, os, socket, struct, time

PHONE, COMPUTER, PORT = "10.9.0.2", "10.9.0.1", 3240
CONTROLLER = "/sys/devices/platform/usbip-vudc.0"
HUB = "/sys/devices/platform/vhci_hcd.0"
HIGH_SPEED = 3  # USB 2, as over an ordinary cable


def address(own):
    """Give the only network card there is this address. Returns its name."""
    card = [os.path.basename(p) for p in glob.glob("/sys/class/net/*") if os.path.exists(p + "/device")][0]
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        for request, value in ((0x8916, own), (0x891C, "255.255.255.0")):  # address, mask
            fcntl.ioctl(s, request, struct.pack("16sHH4s24x", card.encode(), socket.AF_INET, 0, socket.inet_aton(value)))
        fcntl.ioctl(s, 0x8914, struct.pack("16sH22x", card.encode(), 0x1 | 0x40))  # up, running
    return card


def gone(s):
    try:
        return s.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT) == b""
    except BlockingIOError:
        return False
    except OSError:
        return True


def phone_end():
    door = socket.create_server((PHONE, PORT), backlog=1)
    while True:
        s, _ = door.accept()
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        tries = 0
        while not gone(s):
            tries += 1
            try:
                if tries == 40:
                    # The old connection is over, but the controller hasn't noticed.
                    with open(f"{CONTROLLER}/usbip_sockfd", "w") as f:
                        f.write("-1")
                open(f"{CONTROLLER}/dev_desc", "rb").read()  # a gadget is on it
                s.sendall(b"R")
                with open(f"{CONTROLLER}/usbip_sockfd", "w") as f:
                    f.write(str(s.fileno()))
                break
            except OSError:
                time.sleep(0.05)
        s.close()


def in_use():
    line = open(f"{HUB}/status").read().splitlines()[1].split()
    return line[2] != "004"


def computer_end(plugged):
    """Runs forever. `plugged()` says whether the cable is in."""
    while True:
        used = in_use()
        if used and not plugged():
            with open(f"{HUB}/detach", "w") as f:
                f.write("0")
        if used or not plugged():
            time.sleep(0.05)
            continue
        s = socket.socket()
        s.settimeout(0.3)
        try:
            s.connect((PHONE, PORT))
            while plugged():
                try:
                    if s.recv(1) != b"R":
                        break
                except TimeoutError:
                    continue
                s.settimeout(None)
                s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                with open(f"{HUB}/attach", "w") as f:
                    f.write(f"0 {s.fileno()} 65537 {HIGH_SPEED}")
                break
        except OSError:
            time.sleep(0.1)
        s.close()


if __name__ == "__main__":
    # In the installed Luma, which carries the cable beside everything else.
    address(PHONE)
    phone_end()
