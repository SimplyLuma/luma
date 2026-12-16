/*
 * Copyright (C) 2026 Project Luma contributors
 * SPDX-License-Identifier: LGPL-2.1-or-later
 *
 * §7: low battery on a laptop before the review step.
 */

import { _, format } from "../i18n.js";

export const LOW_BATTERY_PERCENT = 30;

/**
 * @param {{present: boolean, capacity: number|null, charging: boolean, acOnline: boolean}|null} battery
 * @param {"download"|"medium"} [duration] which step 7 promise to repeat (model/delivery.js durationClause)
 * @returns {{ block: boolean, strong: string, plain: string }|null}
 */
export const batteryAdvice = (battery, duration = "medium") => {
    if (!battery || !battery.present || battery.acOnline || battery.charging) {
        return null;
    }
    if (typeof battery.capacity !== "number" || battery.capacity >= LOW_BATTERY_PERCENT) {
        return null;
    }
    return {
        block: true,
        plain: duration === "download"
            ? format(_("The battery is at {percent}%, and downloading Luma can take a while."), { percent: battery.capacity })
            : format(_("The battery is at {percent}%, and this usually takes under ten minutes."), { percent: battery.capacity }),
        strong: _("Plug in first."),
    };
};
