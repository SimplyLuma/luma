/* SPDX-License-Identifier: LGPL-2.1-or-later */
import { _, format, ngettext } from "../i18n.js";
import { joinList } from "./format.js";

const value = item => item && typeof item === "object" && "v" in item ? item.v : item;

// Only a manual plan that retains an existing ESP offers this choice. Keep
// automatic plans and newly formatted boot partitions from inheriting it.
export const preserveExistingBootOrder = ({ method, requests = [], choice = true }) =>
    method === "MANUAL" && choice === true && requests.some(request =>
        value(request["mount-point"]) === "/boot/efi" &&
        value(request["format-type"]) === "efi" && !value(request.reformat));

/* GRUB starts Luma from the root partition itself only when that is a plain
 * partition with a file system GRUB reads from its top: not a btrfs subvolume,
 * and nothing locked or assembled from other devices. */
const GRUB_ROOT_FORMATS = ["ext2", "ext3", "ext4", "xfs"];

/** True when this manual plan can only start with a /boot partition of its own. */
export const needsBootPartition = ({ devices = {}, requests = [] }) => {
    const at = mount => requests.find(request => value(request["mount-point"]) === mount);
    const root = at("/");
    if (!root || at("/boot")) {
        return false;
    }
    const device = devices[value(root["device-spec"])];
    return value(device?.type) !== "partition" || !GRUB_ROOT_FORMATS.includes(value(root["format-type"]));
};

/**
 * What happens to the other systems of a computer that starts through BIOS,
 * where Luma's GRUB takes the drive's one startup place.
 *
 * @param {{ firmware: string, systems: Array }|null} others  atlas-boot-others list; null when it could not be read
 * @param {Array} existingSystems  Anaconda's list for the original devices
 * @param {Array<string>} erased   device ids the plan destroys
 * @param {Array<string>} selectedDisks
 * @returns {{ kept: string, lost: { strong: string, plain: string }|null }}
 */
export const otherSystemsStartup = ({ devices = {}, erased = [], existingSystems = [], firmware, others, selectedDisks = [] }) => {
    const none = { kept: "", lost: null };
    if (firmware === "efi") {
        return none;
    }
    const diskOf = id => {
        const parents = value(devices[id]?.parents) || [];
        return parents.length ? diskOf(parents[0]) : id;
    };
    const listed = others?.systems || [];
    const covered = new Set(listed.flatMap(system => system.devices));
    const windowsListed = listed.some(system => system.method === "windows");
    const unlisted = existingSystems
            .map(system => ({ devices: value(system.devices) || [], name: value(system["os-name"]) || "" }))
            .filter(system => system.name && system.devices.length &&
                !system.devices.some(id => erased.includes(id) || covered.has(id)) &&
                !(windowsListed && /windows/i.test(system.name)))
            .map(system => ({ disk: diskOf(system.devices[0]), method: null, name: system.name }));
    const names = systems => [...new Set(systems.map(system => system.name))];
    const kept = names(listed.filter(system => system.method));
    // Another drive keeps its own startup; only this one's is replaced.
    const lost = names([...listed.filter(system => !system.method), ...unlisted]
            .filter(system => selectedDisks.includes(system.disk)));
    return {
        kept: kept.length ? format(_("{systems} will be in the menu when this computer starts."), { systems: joinList(kept) }) : "",
        lost: lost.length
            ? {
                plain: _("Luma replaces what starts this drive, and its menu has no safe way to start what was here before. The files stay where they are."),
                strong: format(ngettext("{systems} will no longer start by itself.", "{systems} will no longer start by themselves.", lost.length),
                               { systems: joinList(lost) }),
            }
            : null,
    };
};
