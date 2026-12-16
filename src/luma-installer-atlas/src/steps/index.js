/*
 * Copyright (C) 2026 Project Luma contributors
 * SPDX-License-Identifier: LGPL-2.1-or-later
 *
 * The installer puts Luma on the disk; first-boot setup (luma-setup) makes it
 * someone's. So Atlas asks only what an installer must: the language and
 * keyboard (its own screens, and the drive passphrase typed at every boot),
 * where to install and whether to lock the drive. The time zone, the account
 * and more apps are asked once, after the first boot, on every device.
 */
import { N_ } from "../i18n.js";
import { DestinationStep } from "./Destination.jsx";
import { FinishedStep } from "./Finished.jsx";
import { InstallingStep } from "./Installing.jsx";
import { LanguageStep } from "./Language.jsx";
import { LockStep } from "./Lock.jsx";
import { ReviewStep } from "./Review.jsx";

/* Names and titles are marked here and translated where shown: _(step.name). */
export const STEPS = [
    { component: LanguageStep, id: "language", name: N_("Language"), title: N_("What language should Luma speak?") },
    { component: DestinationStep, id: "disk", name: N_("Where to install"), title: N_("Where should Luma live?") },
    { component: LockStep, id: "encryption", name: N_("Lock the drive"), title: N_("Should we lock this drive?") },
    { component: ReviewStep, id: "review", name: N_("Review"), title: N_("Here is what will happen.") },
    { component: InstallingStep, id: "installing", name: N_("Installing"), title: N_("Setting up Luma.") },
    { component: FinishedStep, id: "done", name: N_("Finished"), title: N_("Luma is ready.") },
];
