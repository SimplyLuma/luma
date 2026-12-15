/*
 * Copyright (C) 2026 Project Luma contributors
 * SPDX-License-Identifier: LGPL-2.1-or-later
 *
 * Step 3 drive facts, in plain sentences. Everything here is derived from
 * Anaconda's device tree (blivet) and its existing-system scan; nothing is
 * invented. The installer medium is identified by the Atlas probe and is
 * never offered as a target.
 */

import { _, format, N_, ngettext } from "../i18n.js";
import { dotJoin, formatSize, joinList } from "./format.js";

const v = (value) => (value && typeof value === "object" && "v" in value) ? value.v : value;

export const descendants = (devices, id) => {
    const children = v(devices[id]?.children) || [];
    return children.reduce((acc, child) => [...acc, child, ...descendants(devices, child)], []);
};

export const ancestors = (devices, id) => {
    const parents = v(devices[id]?.parents) || [];
    return parents.reduce((acc, parent) => [...acc, parent, ...ancestors(devices, parent)], []);
};

/** "usb", "removable" or "internal", from the bus udev reported. */
export const driveKind = (device) => {
    const attrs = v(device?.attrs) || {};
    const bus = String(attrs.bus || "").toLowerCase();
    if (bus === "usb") {
        return "usb";
    }
    if (v(device?.removable) === true || v(device?.removable) === "True") {
        return "removable";
    }
    return "internal";
};

/* Marked here, translated in driveTitle. */
const KIND_NAMES = {
    internal: N_("Internal drive"),
    removable: N_("Removable drive"),
    usb: N_("USB drive"),
};

export const driveModel = (device) => {
    const attrs = v(device?.attrs) || {};
    const model = String(attrs.model || "").replace(/_/g, " ").trim();
    const vendor = String(attrs.vendor || "").trim();
    const description = String(v(device?.description) || "").trim();
    if (model) {
        return vendor && !model.toLowerCase().startsWith(vendor.toLowerCase()) && !/^ata$/i.test(vendor)
            ? `${vendor} ${model}`
            : model;
    }
    return description || v(device?.name) || "";
};

export const driveTotal = (device) => Number(v(device?.total) ?? v(device?.size) ?? 0);

export const driveTitle = (device) => dotJoin(_(KIND_NAMES[driveKind(device)]), formatSize(driveTotal(device)));

/** Operating systems Anaconda found with any part on this drive. */
export const systemsOnDrive = (devices, existingSystems, disk) => {
    const onDisk = new Set([disk, ...descendants(devices, disk)]);
    return (existingSystems || []).filter(system => (v(system.devices) || []).some(device => onDisk.has(device)));
};

export const hasBitLocker = (devices, disk) => descendants(devices, disk)
        .some(id => v(devices[id]?.formatData?.type) === "bitlocker");

export const usedBytes = (device) => {
    const total = driveTotal(device);
    const free = Number(v(device?.free) ?? total);
    return Math.max(0, total - free);
};

/** Fraction of the drive in use, 0..1, for the capacity bar. */
export const usedFraction = (device) => {
    const total = driveTotal(device);
    return total > 0 ? Math.min(1, usedBytes(device) / total) : 0;
};

const systemNames = (systems) => [...new Set(systems.map(system => v(system["os-name"])).filter(Boolean))];

/**
 * The sentence under a drive's title:
 *   "Empty · Samsung 990 PRO"
 *   "Windows 11 is on this drive · 310 GB used"
 *   "SanDisk Ultra · this is your installer"
 */
export const driveSentence = ({ devices, disk, existingSystems, isInstaller }) => {
    const device = devices[disk];
    const model = driveModel(device);

    if (isInstaller) {
        return model ? format(_("{model} · this is your installer"), { model }) : _("This is your installer");
    }

    const systems = systemNames(systemsOnDrive(devices, existingSystems, disk));
    const used = usedBytes(device);
    // Anaconda reports free space as space outside partitions, so this is
    // what partitions take up, not what files take up. Say exactly that.
    const usedText = format(_("{size} in partitions"), { size: formatSize(used) });
    const plural = systems.length > 1 ? 2 : 1;

    if (hasBitLocker(devices, disk)) {
        const who = systems.length ? joinList(systems) : "Windows";
        return format(ngettext("{systems} is on this drive, locked with BitLocker · {used}", "{systems} are on this drive, locked with BitLocker · {used}", plural),
                      { systems: who, used: usedText });
    }

    if (systems.length) {
        return format(ngettext("{systems} is on this drive · {used}", "{systems} are on this drive · {used}", plural),
                      { systems: joinList(systems), used: usedText });
    }

    if (isEmptyDrive(devices, disk, existingSystems)) {
        return model ? format(_("Empty · {model}"), { model }) : _("Empty");
    }

    return model ? format(_("{used} · {model}"), { model, used: usedText }) : usedText;
};

/** Nothing worth keeping on it: no operating system, no BitLocker, next to no partitions in use. */
export const isEmptyDrive = (devices, disk, existingSystems) => {
    const device = devices[disk];
    if (hasBitLocker(devices, disk) || systemNames(systemsOnDrive(devices, existingSystems, disk)).length) {
        return false;
    }
    const hasContent = descendants(devices, disk).length > 0 && usedBytes(device) >= Math.min(driveTotal(device) * 0.001, 64 * 1024 * 1024);
    return !hasContent;
};

/**
 * Rows for the drive list. Usable disks come from Anaconda; installer disks
 * come from the probe and are shown, disabled, so the person can see that the
 * stick they booted from is known and safe.
 */
export const driveRows = ({ devices, existingSystems, installerDisks = [], requiredSize = 0, usableDisks = [] }) => {
    const rows = usableDisks
            .filter(disk => devices[disk] && !installerDisks.includes(disk))
            .map(disk => ({
                bitlocker: hasBitLocker(devices, disk),
                disk,
                empty: isEmptyDrive(devices, disk, existingSystems),
                disabledReason: requiredSize && driveTotal(devices[disk]) < requiredSize
                    ? format(_("Too small. Luma needs about {size}."), { size: formatSize(requiredSize) })
                    : null,
                isInstaller: false,
                kind: driveKind(devices[disk]),
                sentence: driveSentence({ devices, disk, existingSystems, isInstaller: false }),
                systems: systemNames(systemsOnDrive(devices, existingSystems, disk)),
                title: driveTitle(devices[disk]),
                total: driveTotal(devices[disk]),
                used: usedFraction(devices[disk]),
            }));

    installerDisks.filter(disk => devices[disk]).forEach(disk => rows.push({
        bitlocker: false,
        disk,
        disabledReason: _("this is your installer"),
        empty: false,
        isInstaller: true,
        kind: driveKind(devices[disk]),
        sentence: driveSentence({ devices, disk, existingSystems, isInstaller: true }),
        systems: [],
        title: driveTitle(devices[disk]),
        total: driveTotal(devices[disk]),
        used: null,
    }));

    return rows;
};

/**
 * Keep what was learned about every drive. After Anaconda resets a plan its
 * device tree holds only the selected drives, so the other drives, and the
 * systems on them, would otherwise vanish from step 3 and from the review
 * warning that must name them. The first complete view of a drive wins;
 * a later tree may be a plan, not the drive as it is. Looking for drives again
 * starts from nothing.
 */
export const mergeDriveFacts = (previous, { devices = {}, disks = [], existingSystems = [] }) => {
    const facts = {
        devices: { ...(previous?.devices || {}) },
        existingSystems: [...(previous?.existingSystems || [])],
    };
    disks.filter(disk => devices[disk]).forEach(disk => {
        if (previous?.devices?.[disk]) {
            return;
        }
        [disk, ...descendants(devices, disk)].forEach(id => {
            if (devices[id]) {
                facts.devices[id] = devices[id];
            }
        });
    });
    existingSystems.forEach(system => {
        const key = `${v(system["os-name"])}|${(v(system.devices) || []).join(",")}`;
        if (!facts.existingSystems.some(known => `${v(known["os-name"])}|${(v(known.devices) || []).join(",")}` === key)) {
            facts.existingSystems.push(system);
        }
    });
    return facts;
};

const firmwareHiddenText = (hiddenStorage) => {
    switch (hiddenStorage) {
    case "rst-raid":
        return _("This computer's drive is hidden by a firmware setting. Restart, open the firmware setup (often F2 or Del), set Storage or SATA Operation to AHCI instead of RAID, then start the installer again.");
    case "vmd":
        return _("This computer's drive is hidden by a firmware setting. Restart, open the firmware setup (often F2 or Del), turn off Intel VMD, or set Storage to AHCI instead of RAID, then start the installer again.");
    default:
        return null;
    }
};

/**
 * §7 whole-list states, or null when there is something to choose.
 * hiddenStorage is atlas-probe's firmwareHiddenStorage: the internal drive
 * exists but the firmware's storage mode keeps it from Linux.
 */
export const driveListProblem = ({ hiddenStorage = null, rows, requiredSize }) => {
    const targets = rows.filter(row => !row.isInstaller);
    if (targets.length === 0 && firmwareHiddenText(hiddenStorage)) {
        return {
            detail: _("If Windows is on that drive and you want to keep it, switch Windows to AHCI before you change the setting."),
            kind: "firmware-hidden",
            text: firmwareHiddenText(hiddenStorage),
        };
    }
    if (targets.length === 0) {
        return rows.some(row => row.isInstaller)
            ? { kind: "only-installer", text: _("The only drive here is the installer itself. Add another drive to install Luma on.") }
            : { kind: "none", text: _("Luma cannot find a drive to install on. Check that the drive is connected, then look again.") };
    }
    if (requiredSize && targets.every(row => row.total < requiredSize)) {
        const largest = Math.max(...targets.map(row => row.total));
        return {
            kind: "too-small",
            text: format(_("Luma needs about {size}; the largest drive here is {largest}."), { largest: formatSize(largest), size: formatSize(requiredSize) }),
        };
    }
    return null;
};
