/* SPDX-License-Identifier: LGPL-2.1-or-later */
import assert from "node:assert/strict";
import { test } from "node:test";
import { needsBootPartition, otherSystemsStartup, preserveExistingBootOrder } from "../../src/model/bootloader.js";

const esp = { "mount-point": "/boot/efi", "format-type": "efi", reformat: false };
test("manual reuse keeps the existing default unless explicitly changed", () => {
    assert.equal(preserveExistingBootOrder({ method: "MANUAL", requests: [esp] }), true);
    assert.equal(preserveExistingBootOrder({ method: "MANUAL", requests: [esp], choice: false }), false);
    assert.equal(preserveExistingBootOrder({ method: "MANUAL", requests: [esp], choice: "true" }), false);
});
test("automatic, reformatted and non-EFI plans cannot inherit the manual choice", () => {
    for (const method of ["AUTOMATIC", "CUSTOM", undefined]) {
        assert.equal(preserveExistingBootOrder({ method, requests: [esp], choice: true }), false);
    }
    for (const requests of [[], [{ ...esp, reformat: true }], [{ ...esp, "format-type": "vfat" }], [{ ...esp, "mount-point": "/boot" }]]) {
        assert.equal(preserveExistingBootOrder({ method: "MANUAL", requests, choice: true }), false);
    }
});
test("the real manual D-Bus variant shape obeys the same preservation rules", () => {
    const requests = [Object.fromEntries(Object.entries(esp).map(([key, v]) => [key, { v }]))];
    assert.equal(preserveExistingBootOrder({ method: "MANUAL", requests, choice: true }), true);
    requests[0].reformat.v = true;
    assert.equal(preserveExistingBootOrder({ method: "MANUAL", requests, choice: true }), false);
});

const v = value => ({ v: value });
const part = (parent, type = "partition") => ({ parents: v([parent]), type: v(type) });
const devices = { sda: { parents: v([]), type: v("disk") }, sda1: part("sda"), sda2: part("sda"), sda3: part("sda"),
                  sdb: { parents: v([]), type: v("disk") }, sdb1: part("sdb"),
                  root: part("sda3", "btrfs subvolume"), luks: part("sda3", "luks/dm-crypt") };
const slash = (device, format) => ({ "device-spec": device, "format-type": format, "mount-point": "/", reformat: true });
test("/ starts without a /boot only from a plain partition GRUB can read", () => {
    for (const format of ["ext4", "xfs"]) {
        assert.equal(needsBootPartition({ devices, requests: [slash("sda3", format)] }), false);
    }
    for (const [device, format] of [["root", "btrfs"], ["sda3", "btrfs"], ["luks", "ext4"], ["gone", "ext4"]]) {
        assert.equal(needsBootPartition({ devices, requests: [slash(device, format)] }), true, `${device} ${format}`);
        assert.equal(needsBootPartition({ devices, requests: [slash(device, format),
            { "device-spec": "sda1", "format-type": "ext4", "mount-point": "/boot", reformat: true }] }), false);
    }
    assert.equal(needsBootPartition({ devices, requests: [] }), false);
});

const seen = (name, ...ids) => ({ devices: v(ids), "os-name": v(name) });
const listed = (name, method, disk, ...ids) => ({ devices: ids, disk, method, name });
const bios = systems => ({ firmware: "bios", systems });
const startup = (others, more = {}) => otherSystemsStartup({ devices, firmware: others?.firmware, others, selectedDisks: ["sda"], ...more });
test("BIOS: the review names the systems Luma's menu starts", () => {
    const result = startup(bios([listed("Debian", "grub", "sda", "sda2", "sda1")]), { existingSystems: [seen("Debian GNU/Linux 13", "sda2")] });
    assert.match(result.kept, /^Debian will be in the menu/);
    assert.equal(result.lost, null);
});
test("BIOS: a system Luma's menu cannot start is named before anything is written", () => {
    assert.match(startup(bios([listed("Old", null, "sda", "sda2")])).lost.strong, /^Old will no longer start by itself/);
    // Anaconda saw a system the finder did not.
    assert.match(startup(bios([]), { existingSystems: [seen("Arch Linux", "sda2")] }).lost.strong, /^Arch Linux will/);
    // The finder failed: promise nothing.
    assert.match(startup(null, { existingSystems: [seen("Arch Linux", "sda2")] }).lost.strong, /^Arch Linux will/);
});
test("nothing is said about erased systems, other drives' startup, or on UEFI", () => {
    const arch = [seen("Arch Linux", "sda2")];
    assert.deepEqual(startup(bios([]), { erased: ["sda2"], existingSystems: arch }), { kept: "", lost: null });
    assert.deepEqual(startup(bios([listed("Old", null, "sdb", "sdb1")])), { kept: "", lost: null });
    assert.deepEqual(startup({ firmware: "efi", systems: [] }, { existingSystems: arch }), { kept: "", lost: null });
});
test("Windows' startup partition covers the partition Anaconda names", () => {
    const result = startup(bios([listed("Windows", "windows", "sda", "sda1")]), { existingSystems: [seen("Windows 10", "sda2")] });
    assert.match(result.kept, /^Windows will/);
    assert.equal(result.lost, null);
});
