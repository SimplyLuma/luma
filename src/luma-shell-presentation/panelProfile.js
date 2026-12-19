// SPDX-License-Identifier: Apache-2.0
// Direct display-profile fallback for Shell chrome without a Presentation,
// notably the greeter. This module deliberately does not import Main: panel,
// keyboard and login modules can all use it without a circular import.
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';

import {displayProfileFromState, readDisplayProfiles} from './safeAreas.js';

export {sameDisplayMonitor} from './safeAreas.js';

// Display profiles are immutable package/admin metadata. Read them once, with
// the administrator's /etc file taking precedence over the packaged default.
let panelProfiles;
function readPanelProfiles() {
    if (panelProfiles !== undefined)
        return panelProfiles;
    panelProfiles = null;
    for (const path of ['/etc/luma/display-geometry.json', '/usr/share/luma/display-geometry.json']) {
        try {
            const [ok, bytes] = GLib.file_get_contents(path);
            if (ok)
                panelProfiles = readDisplayProfiles(new TextDecoder().decode(bytes));
            if (panelProfiles)
                break;
        } catch { /* A display without a profile keeps its normal insets. */ }
    }
    return panelProfiles;
}

// The caller owns the serial and cancellable and ignores replies for an old
// monitor. A failed or unavailable DisplayConfig reply means normal insets,
// never a guessed transform.
export function refreshPanelProfile(cancellable, monitor, callback) {
    const profiles = readPanelProfiles();
    if (cancellable.is_cancelled())
        return;
    if (!monitor || !profiles) {
        callback(null, monitor);
        return;
    }
    Gio.DBus.session.call('org.gnome.Mutter.DisplayConfig', '/org/gnome/Mutter/DisplayConfig',
        'org.gnome.Mutter.DisplayConfig', 'GetCurrentState', null, null,
        Gio.DBusCallFlags.NONE, 3000, cancellable, (bus, result) => {
            if (cancellable.is_cancelled())
                return;
            let profile = null;
            try {
                const state = bus.call_finish(result).deep_unpack();
                profile = displayProfileFromState(profiles, state, monitor);
            } catch (error) {
                console.warn(`Display exclusion transform unavailable: ${error.message}`);
            }
            if (!cancellable.is_cancelled())
                callback(profile, monitor);
        });
}
