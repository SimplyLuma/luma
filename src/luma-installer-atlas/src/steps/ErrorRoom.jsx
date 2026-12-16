/*
 * Copyright (C) 2026 Project Luma contributors
 * SPDX-License-Identifier: LGPL-2.1-or-later
 *
 * When the installer itself fails (the backend stops, a module cannot be
 * read), the same room says so plainly and offers the log and a restart.
 * Replaces anaconda-webui 68's PatternFly error dialog and bug-report flow.
 */
import React, { useEffect, useState } from "react";

import { exitGui } from "../helpers/exit.js";
import { _, format } from "../i18n.js";

import { Actions, Button, Note, Spacer, Warn } from "../atlas/components.jsx";
import { saveLogs, setKeyringIntent } from "../system/host.js";

export const ErrorRoom = ({ exception }) => {
    const [logs, setLogs] = useState(null);
    const detail = [exception?.context ? _(exception.context) : null, exception?.message].filter(Boolean).join(" ");

    // An install that failed never reaches the %post that removes the
    // password handed over for saved passwords; remove it here.
    useEffect(() => {
        setKeyringIntent(null).catch(() => {});
    }, []);

    const onSave = async () => {
        setLogs({ saving: true });
        try {
            const result = await saveLogs([]);
            setLogs({ text: result.ok ? format(_("Saved to {drive} as {file}."), { drive: result.label, file: result.file }) : _("Plug in a USB drive to save the log to, then try again.") });
        } catch (error) {
            setLogs({ text: _("The log could not be saved. Plug in a USB drive, then try again.") });
        }
    };

    return (
        <div className="install-body">
            <div className="install-panels">
                <section className="install-panel" aria-labelledby="error-title" data-step="error">
                    <h1 className="install-title" id="error-title">{_("Something went wrong.")}</h1>
                    <p className="install-lede">
                        {_("The installer stopped unexpectedly. Save the log so someone can see what happened, then restart.")}
                    </p>
                    {detail && <Warn plain={detail} />}
                    {logs?.text && <Note live>{logs.text}</Note>}
                    <Actions>
                        <Button variant="quiet" busy={logs?.saving} onClick={onSave}>{_("Save the log")}</Button>
                        <Spacer />
                        <Button variant="primary" onClick={exitGui}>{_("Restart")}</Button>
                    </Actions>
                </section>
            </div>
        </div>
    );
};
