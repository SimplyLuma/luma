/*
 * Copyright (C) 2026 Project Luma contributors
 * SPDX-License-Identifier: LGPL-2.1-or-later
 *
 * Step 6 sentences. The warning names the drive that will change and every
 * drive that will not be touched, because the second half is what people are
 * afraid of. The primary button is the only place "erase" is a button.
 */

import { descendants, driveModel, driveTotal, systemsOnDrive } from "./drives.js";
import { _, format, N_, ngettext } from "../i18n.js";
import { formatSize, joinList } from "./format.js";

const v = (value) => (value && typeof value === "object" && "v" in value) ? value.v : value;

const capitalise = (text) => text ? text[0].toUpperCase() + text.slice(1) : text;

/**
 * "the 1 TB drive", "the 500 GB drive with Windows 11 on it",
 * "your installer USB drive". When two drives would read the same, the model
 * name is added so the sentence stays unambiguous.
 */
export const describeDrive = ({ devices, disk, existingSystems, installerDisks = [], others = [] }) => {
    if (installerDisks.includes(disk)) {
        return _("your installer USB drive");
    }
    const size = formatSize(driveTotal(devices[disk]));
    const clash = others.some(other => other !== disk && !installerDisks.includes(other) &&
        formatSize(driveTotal(devices[other])) === size);
    const model = clash ? driveModel(devices[disk]) : "";
    const systems = [...new Set(systemsOnDrive(devices, existingSystems, disk).map(system => v(system["os-name"])))];
    const values = { model, size, systems: joinList(systems) };
    if (systems.length) {
        return model ? format(_("the {size} {model} drive with {systems} on it"), values) : format(_("the {size} drive with {systems} on it"), values);
    }
    return model ? format(_("the {size} {model} drive"), values) : format(_("the {size} drive"), values);
};

const destroyedOn = ({ actions, devices, disk }) => {
    const onDisk = new Set([disk, ...descendants(devices, disk)]);
    return (actions || []).filter(action => v(action["action-type"]) === "destroy" && onDisk.has(v(action["device-id"])));
};

/**
 * @returns {{ strong: string, plain: string }}
 */
export const reviewWarning = ({
    actions = [],
    devices = {},
    existingSystems = [],
    installerDisks = [],
    reformatted = [],
    scenarioId,
    selectedDisks = [],
    usableDisks = [],
}) => {
    const disk = selectedDisks[0];
    const allDisks = [...new Set([...usableDisks, ...installerDisks])].filter(d => devices[d]);
    const size = disk ? formatSize(driveTotal(devices[disk])) : "";

    const untouched = allDisks.filter(d => !selectedDisks.includes(d));
    const untouchedDescriptions = untouched
            .sort((a, b) => Number(installerDisks.includes(a)) - Number(installerDisks.includes(b)))
            .map(d => describeDrive({ devices, disk: d, existingSystems, installerDisks, others: allDisks }));
    const untouchedSentence = untouchedDescriptions.length
        ? format(ngettext("{drives} will not be touched.", "{drives} will not be touched.", untouchedDescriptions.length > 1 ? 2 : 1),
                 { drives: capitalise(joinList(untouchedDescriptions)) })
        : "";

    const selectedSystems = disk
        ? [...new Set(systemsOnDrive(devices, existingSystems, disk).map(system => v(system["os-name"])))]
        : [];

    const plural = reformatted.length > 1 ? 2 : 1;
    let strong;
    let lead = "";
    switch (scenarioId) {
    case "erase-all":
        strong = selectedSystems.length
            ? format(_("Everything on the {size} drive, including {systems}, will be erased."), { size, systems: joinList(selectedSystems) })
            : format(_("Everything on the {size} drive will be erased."), { size });
        break;
    case "use-free-space": {
        const destroyed = destroyedOn({ actions, devices, disk });
        strong = destroyed.length
            ? format(_("Some partitions on the {size} drive will be erased."), { size })
            : format(_("Luma will use the free space on the {size} drive."), { size });
        lead = destroyed.length ? "" : _("Nothing already on it will be erased.");
        break;
    }
    case "home-reuse":
        strong = format(_("The system on the {size} drive will be replaced."), { size });
        lead = _("Your home folder is kept.");
        break;
    case "mount-point-mapping":
        strong = reformatted.length
            ? format(ngettext("{mounts} will be formatted, and what is on it erased.", "{mounts} will be formatted, and what is on them erased.", plural),
                     { mounts: capitalise(joinList(reformatted)) })
            : _("No partitions will be formatted.");
        break;
    default:
        strong = "";
    }

    return { plain: [lead, untouchedSentence].filter(Boolean).join(" "), strong };
};

export const primaryLabel = ({ reformatted = [], scenarioId }) => {
    switch (scenarioId) {
    case "erase-all":
        return _("Erase this drive and install");
    case "home-reuse":
        return _("Replace the system and install");
    case "mount-point-mapping":
        return reformatted.length ? _("Format and install") : _("Install Luma");
    default:
        return _("Install Luma");
    }
};

/* Marked here; shown through _(METHOD_NAMES[id]). */
export const METHOD_NAMES = {
    "erase-all": N_("Use the whole drive"),
    "home-reuse": N_("Reinstall Luma"),
    "mount-point-mapping": N_("I will choose the partitions myself"),
    "use-free-space": N_("Share with what is already there"),
};
