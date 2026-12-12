// SPDX-License-Identifier: Apache-2.0
// What the power button does, without the Shell (powerButton.js acts on it).
// Tested by tests/gnome-shell/power-button-policy.js.

// Declared device classes (/etc/luma-device-class) and hostnamed chassis that
// sleep like an iPad or a phone: lock and screen off at once, never system
// suspend from the button. Touch cannot wake s2idle, and mutter's
// double-tap-to-wake needs the system awake; the idle policy suspends later.
export const PORTABLE = ['handheld', 'handset', 'phone', 'mobile', 'tablet', 'watch'];

// Holding the key this long opens the power menu (iOS and Android).
export const LONG_PRESS_MS = 1000;

// Some devices report the press that woke them once they have resumed; it
// must not put them straight back to sleep (gsd-media-keys waits likewise).
export const RESUME_QUIET_MS = 1500;

// A press this soon after a wake key (double-tap) is the same gesture.
export const WAKE_QUIET_MS = 400;

export function isPortable({deviceClass = '', chassis = '', presentation = 'desktop'} = {}) {
    if (PORTABLE.includes(deviceClass) || PORTABLE.includes(chassis))
        return true;
    // A convertible folded into a tablet sleeps like one.
    return presentation === 'tablet' || presentation === 'mobile';
}

// The short press for power-button-action (org.gnome.settings-daemon.plugins.power):
//   'sleep'     the device's sleep (sleepMethod)
//   'hibernate' hibernate where logind can, else sleep
//   'dialog'    the power off dialog (GNOME's 'interactive')
//   'blank'     lock and turn the screen off
//   'none'      nothing
// On the lock screen the dialog is not offered (GNOME did nothing there): the
// press turns the screen off.
export function shortPress(setting, {locked = false} = {}) {
    switch (setting) {
    case 'nothing':
        return 'none';
    case 'interactive':
        return locked ? 'blank' : 'dialog';
    case 'hibernate':
        return 'hibernate';
    default:
        return 'sleep';
    }
}

// logind's ListInhibitors rows (what, who, why, mode, uid, pid): does one
// block sleep? A delay lock (the Shell's own, gsd's) does not.
export function sleepBlocked(inhibitors = []) {
    return inhibitors.some(([what, , , mode]) =>
        mode === 'block' && String(what).split(':').includes('sleep'));
}

// How 'sleep' sleeps: a laptop or desktop suspends, as a Mac does, when logind
// can without asking and nothing blocks it; otherwise, and on a tablet or a
// phone, the device locks and turns its screen off.
export function sleepMethod({portable = false, canSuspend = 'na', blocked = false} = {}) {
    if (portable)
        return 'blank';
    return canSuspend === 'yes' && !blocked ? 'suspend' : 'blank';
}
