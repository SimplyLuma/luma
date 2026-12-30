/*
 * Copyright (C) 2026 Project Luma contributors
 * SPDX-License-Identifier: LGPL-2.1-or-later
 *
 * Step 7: Anaconda task progress -> the five Atlas phases.
 *
 * Anaconda 44.30 (pyanaconda/modules/boss/installation.py) runs one queue:
 *   installation: ENVIRONMENT, STORAGE, ENVIRONMENT (pre scripts),
 *                 SOFTWARE (pre-install, payload), STORAGE (late),
 *                 BOOTLOADER (install), SYSTEM (post-install), [STORAGE snapshot]
 *   configuration: SYSTEM (certificates, OS, network, users, add-ons),
 *                 BOOTLOADER (initramfs), security, storage,
 *                 SYSTEM (write configs, %post scripts)
 *
 * Phases light in turn and never go backwards:
 *   0 Preparing the drive          ENVIRONMENT, STORAGE
 *   1 Installing Luma              SOFTWARE
 *   2 Setting up your system       BOOTLOADER install, SYSTEM configuration and
 *                                  BOOTLOADER again (initramfs)
 *   3 Setting up your apps         a script of Luma's kickstart, which Anaconda
 *                                  counts as one silent step: it reports itself
 *                                  (applyApps), in bytes of apps unpacked
 *   4 Finishing up                 what follows it
 * A release without that script goes from 2 to the end.
 */

import { _, N_ } from "../i18n.js";

/* Marked here; shown through _(label). */
export const PHASES = [
    N_("Preparing the drive"),
    N_("Installing Luma"),
    N_("Setting up your system"),
    N_("Setting up your apps"),
    N_("Finishing up"),
];

export const initialProgress = () => ({
    apps: 0,
    best: 0,
    category: null,
    done: false,
    failed: false,
    message: "",
    phase: 0,
    payloadMeasured: false,
    step: 0,
    steps: 0,
    subFraction: 0,
});

export const applyCategory = (state, category) => {
    let phase = state.phase;

    switch (category) {
    case "ENVIRONMENT_CONFIGURATION":
    case "STORAGE_CONFIGURATION":
        phase = Math.max(phase, 0);
        break;
    case "SOFTWARE_INSTALLATION":
        phase = Math.max(phase, 1);
        break;
    case "BOOTLOADER_INSTALLATION":
    case "SYSTEM_CONFIGURATION":
        phase = Math.max(phase, 2);
        break;
    default:
        break;
    }

    return { ...state, category, phase, subFraction: 0 };
};

/* What the kickstart writes while the apps are unpacked:
 * { state: "installing" | "finished", done, total } */
export const applyApps = (state, report) => {
    if (state.done || state.failed || !["installing", "finished"].includes(report?.state)) {
        return state;
    }
    if (report.state === "finished") {
        return { ...state, phase: Math.max(state.phase, 4) };
    }
    const fraction = report.total > 0 ? Math.min(1, Math.max(0, report.done / report.total)) : 0;
    return { ...state, apps: Math.max(state.apps, fraction), phase: Math.max(state.phase, 3) };
};

/* The payload task reports its own percentage ("Receiving objects: 45% ...")
 * while the step counter stands still; use it to keep the meter moving. */
const PERCENT = /(\d{1,3}(?:\.\d+)?)\s*%/;

export const applyProgress = (state, step, message) => {
    const next = { ...state, message: message || state.message };
    if (typeof step === "number" && step >= state.step) {
        if (step > state.step) {
            next.subFraction = 0;
        }
        next.step = step;
    }
    const match = message ? PERCENT.exec(message) : null;
    if (state.category === "SOFTWARE_INSTALLATION") {
        // A local OSTree pull reports "Writing objects" without a count.
        // Missing measurement is activity, not a frozen invented percentage.
        next.payloadMeasured = !!match;
    }
    if (match && state.category === "SOFTWARE_INSTALLATION") {
        next.subFraction = Math.min(0.99, Math.max(state.subFraction, Number(match[1]) / 100));
    }
    return next;
};

export const applySteps = (state, steps) => ({ ...state, steps: Number(steps) || state.steps });

export const applySucceeded = (state) => ({ ...state, done: true, phase: PHASES.length, subFraction: 0 });

export const applyFailed = (state) => ({ ...state, failed: true });

/*
 * Where installs spend their time. Anaconda counts 49 tasks and the payload is
 * one of them, but in a VM install of an OSTree payload it took 380 of 388
 * seconds; the apps after it take about a tenth of that. Each band is filled
 * only by what is reported: task steps, the payload's own "Receiving objects:
 * N%" messages, and the apps' bytes.
 */
const BANDS = [
    { end: 5, start: 0 },
    { end: 84, start: 5 },
    { end: 88, start: 84 },
    { end: 98, start: 88 },
    { end: 99, start: 98 },
];

/** Whole-number percentage. Never shows 100 until Anaconda says it succeeded. */
export const percent = (state) => {
    if (state.done) {
        return 100;
    }
    if (state.phase === 1 && state.category === "SOFTWARE_INSTALLATION" && !state.payloadMeasured) {
        return null;
    }
    const band = BANDS[Math.min(state.phase, BANDS.length - 1)];
    let within;
    if (state.phase === 1) {
        within = state.subFraction;
    } else if (state.phase === 3) {
        within = state.apps;
    } else {
        within = state.steps ? Math.min(1, state.step / state.steps) : 0;
    }
    const value = band.start + (band.end - band.start) * within;
    return Math.max(state.best || 0, Math.min(99, Math.floor(value)));
};

/** Keep the meter from moving backwards between reports. */
export const remember = (state) => ({ ...state, best: percent(state) ?? state.best });

/** "done" | "doing" | "todo" for each phase. */
export const phaseStates = (state) => PHASES.map((phase, index) => {
    if (state.done || index < state.phase) {
        return "done";
    }
    return index === state.phase ? (state.failed ? "failed" : "doing") : "todo";
});

/** §7 failure copy, in the words of the phase that failed. */
export const failureSentence = (state) => {
    const strong = [
        _("Something went wrong while preparing the drive."),
        _("Something went wrong while copying."),
        _("Something went wrong while setting things up."),
        _("Something went wrong while setting things up."),
        _("Something went wrong while finishing off."),
    ][Math.min(state.phase, 4)];
    return {
        plain: _("Nothing on your other drives was touched."),
        strong,
    };
};
