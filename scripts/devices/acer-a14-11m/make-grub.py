#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Rewrite the ARM nightly ISO's grub.cfg for the Acer Aspire 14 AI medium:
every entry boots kernel-acer-a14-11m with the A14-11M device tree; the
generic-kernel entries are dropped (that kernel cannot start this laptop)
and the media check goes (the medium is changed, so its checksum would not).
usage: make-grub.py SOURCE TARGET"""
import re
import sys

source, target = sys.argv[1], sys.argv[2]
text = open(source, encoding="utf-8").read()
volid = re.search(r"search --no-floppy --set=root -l '([^']+)'", text).group(1)
title = re.search(r"menuentry 'Install (Luma \([^']+\))'", text).group(1)
d = "/images/acer-a14-11m"
dtb = f"{d}/x1p42100-acer-aspire-14-ai.dtb"
base = f"inst.stage2=hd:LABEL={volid} ro rd.live.ram=1"
# DSPs stay off in the installer (no firmware there; a USB-C ADSP start could
# reset the port holding the stick). tpm2_wait: Acer's firmware reports a TPM
# Linux has no driver for (Swift Go 14 owner report, same firmware family).
dev = ("modprobe.blacklist=qcom_q6v5_pas rd.driver.blacklist=qcom_q6v5_pas "
       "clk_ignore_unused pd_ignore_unused systemd.tpm2_wait=0")
init = f"/images/pxeboot/initrd.img {d}/a14-overlay.img"


def entry(name, args, tree=True, indent=""):
    lines = [f"{indent}menuentry '{name}' --class red --class gnu-linux --class gnu --class os {{",
             f"{indent}\tlinux {d}/vmlinuz {args}"]
    if tree:
        lines.append(f"{indent}\tdevicetree {dtb}")
    lines += [f"{indent}\tinitrd {init}", f"{indent}}}"]
    return "\n".join(lines) + "\n"


marker = "### BEGIN /etc/grub.d/10_linux ###\n"
assert text.count(marker) == 1
head = text.split(marker)[0]
head = head.replace("set timeout_style=hidden\nset timeout=1\n", "set timeout_style=menu\nset timeout=5\n")
assert "set timeout=5" in head
menu = marker
menu += entry(f"Install {title} on Acer Aspire 14 AI", f"{base} rhgb quiet {dev}")
menu += "submenu 'Troubleshooting -->' {\n"
menu += entry("Acer Aspire 14 AI: install in basic graphics mode", f"{base} nomodeset {dev}", indent="\t")
menu += entry("Acer Aspire 14 AI: install with boot messages on screen", f"{base} {dev}", indent="\t")
menu += entry("Acer Aspire 14 AI: rescue a Luma system", f"{base} inst.rescue {dev}", indent="\t")
menu += entry("A14-11M kernel without device tree (virtual machine test)",
              f"{base} luma.a14=force console=ttyAMA0 console=tty0", tree=False, indent="\t")
menu += "}\n"
out = head + menu
assert "pxeboot/vmlinuz" not in out and "rd.live.check" not in out
open(target, "w", encoding="utf-8").write(out)
print(out)
