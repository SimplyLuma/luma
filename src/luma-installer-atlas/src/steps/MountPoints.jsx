/*
 * Copyright (C) 2026 Project Luma contributors
 * SPDX-License-Identifier: LGPL-2.1-or-later
 *
 * Step 4, by hand · Which partition goes where?
 *
 * NOT DESIGNED (handoff §9). This is Anaconda's mount point assignment
 * (anaconda-webui 68 MountPointMapping.jsx: MANUAL partitioning, gathered
 * requests, platform mount point constraints, reformat rules) presented with
 * Atlas's own components so the expert path is a real tool rather than a row
 * that opens nothing. It assigns existing partitions; it does not create,
 * resize or delete them.
 */
import React, { useContext, useEffect, useMemo, useState } from "react";

import { getMountPointConstraints } from "../apis/storage_devicetree.js";
import { gatherRequests, setManualPartitioningRequests } from "../apis/storage_partitioning.js";

import { error as logError } from "../helpers/log.js";
import { _, format, N_, ngettext } from "../i18n.js";
import { getDeviceAncestors, getDeviceChildren, requestsFromDbus, requestsToDbus } from "../helpers/storage.js";
import { needsBootPartition, preserveExistingBootOrder } from "../model/bootloader.js";
import { dotJoin, formatSize, joinList } from "../model/format.js";

import { StorageContext } from "../contexts/Common.jsx";

import { getNewPartitioning, useOriginalDevices } from "../hooks/Storage.jsx";

import {
    Actions, Button, Loading, Note, SelectField, Spacer, Step, SwitchRow, Warn,
} from "../atlas/components.jsx";
import { applyPlan } from "./Lock.jsx";

const v = (value) => (value && typeof value === "object" && "v" in value) ? value.v : value;

/* Labels are marked here and translated in the select: _(use.label). */
const USES = [
    { label: N_("Not used"), value: "" },
    { label: N_("/ (the system)"), value: "/" },
    { label: "/boot", value: "/boot" },
    { label: "/boot/efi", value: "/boot/efi" },
    { label: "/home", value: "/home" },
    { label: "/var", value: "/var" },
    { label: "swap", value: "swap" },
];

export const MountPoints = ({ answers, back, continueRef, index, invalidateAfter, next, panelRef, setAnswers }) => {
    const { diskSelection } = useContext(StorageContext);
    const devices = useOriginalDevices();
    const [partitioning, setPartitioning] = useState(answers.manualPath || null);
    const [requests, setRequests] = useState(answers.manualRequests || null);
    const [constraints, setConstraints] = useState([]);
    const [keepBootOrder, setKeepBootOrder] = useState(typeof answers.manualKeepBootOrder === "boolean" ? answers.manualKeepBootOrder : true);
    const [busy, setBusy] = useState(false);
    const [report, setReport] = useState(null);
    const [failure, setFailure] = useState(null);

    useEffect(() => {
        if (partitioning && requests) {
            return;
        }
        let cancelled = false;
        (async () => {
            try {
                const path = await getNewPartitioning({ method: "MANUAL", storageScenarioId: "mount-point-mapping" });
                const gathered = requestsFromDbus(await gatherRequests({ partitioning: path }));
                const limits = await getMountPointConstraints({ diskNames: diskSelection.selectedDisks });
                if (!cancelled) {
                    setPartitioning(path);
                    setRequests(gathered);
                    setConstraints(limits);
                }
            } catch (exception) {
                logError("atlas: reading partitions failed", exception?.message);
                !cancelled && setFailure(_("Luma could not read the partitions on this drive."));
            }
        })();
        return () => { cancelled = true };
    }, [diskSelection.selectedDisks, partitioning, requests]);

    useEffect(() => {
        if (!constraints.length && diskSelection.selectedDisks.length) {
            getMountPointConstraints({ diskNames: diskSelection.selectedDisks }).then(setConstraints).catch(() => {});
        }
    }, [constraints.length, diskSelection.selectedDisks]);

    const rows = useMemo(() => (requests || [])
            .filter(request => request["device-spec"] && devices[request["device-spec"]])
            .filter(request => {
                const ancestors = getDeviceAncestors(devices, request["device-spec"]);
                return diskSelection.selectedDisks.some(disk => [request["device-spec"], ...ancestors].includes(disk));
            }), [devices, diskSelection.selectedDisks, requests]);

    const update = (deviceSpec, change) => {
        invalidateAfter(index);
        setReport(null);
        setRequests(current => current.map(request => {
            if (request["device-spec"] !== deviceSpec) {
                return request;
            }
            const nextRequest = { ...request, ...change };
            if (change["mount-point"] !== undefined) {
                nextRequest["mount-point"] = change["mount-point"] === "swap" ? "" : change["mount-point"];
                nextRequest["format-type"] = change["mount-point"] === "swap" ? "swap" : request["format-type"];
                if (change["mount-point"] === "/") {
                    nextRequest.reformat = true;
                }
            }
            return nextRequest;
        }));
    };

    const reusedEfi = preserveExistingBootOrder({ method: "MANUAL", requests: rows });
    const assigned = rows.filter(request => request["mount-point"] || request["format-type"] === "swap" && request.reformat);
    const mounts = assigned.map(request => request["mount-point"]).filter(Boolean);
    const duplicates = mounts.filter((mount, i) => mounts.indexOf(mount) !== i);
    const missing = constraints
            .filter(constraint => v(constraint.required) && v(constraint["mount-point"]) && !mounts.includes(v(constraint["mount-point"])))
            .map(constraint => v(constraint["mount-point"]));
    const reformatConflicts = rows.filter(request => {
        if (!request.reformat) {
            return false;
        }
        return getDeviceChildren({ device: request["device-spec"], deviceData: devices })
                .some(child => rows.find(r => r["device-spec"] === child && (r["mount-point"] && !r.reformat)));
    });

    const problems = [
        missing.length ? format(_("Choose a partition for {mounts}."), { mounts: joinList(missing) }) : null,
        needsBootPartition({ devices, requests: rows }) ? _("Luma cannot start from the partition you chose for / on its own. Choose a partition for /boot as well, or use an ext4 or XFS partition for /.") : null,
        duplicates.length ? format(ngettext("{mounts} is assigned twice.", "{mounts} are assigned twice.", new Set(duplicates).size > 1 ? 2 : 1), { mounts: joinList([...new Set(duplicates)]) }) : null,
        reformatConflicts.length ? _("A partition you are formatting holds another partition you are keeping. Format both, or neither.") : null,
    ].filter(Boolean);

    const valid = !!partitioning && !!requests && !busy && problems.length === 0 && mounts.includes("/");

    const onContinue = async () => {
        if (!valid) {
            return;
        }
        setBusy(true);
        setFailure(null);
        try {
            await setManualPartitioningRequests({ partitioning, requests: requestsToDbus(requests) });
            const result = await applyPlan({ devices, keepBootOrder: reusedEfi && keepBootOrder, partitioning });
            setReport(result);
            if (!result.errors.length) {
                setAnswers(current => ({
                    ...current,
                    manualKeepBootOrder: reusedEfi && keepBootOrder,
                    manualPath: partitioning,
                    manualRequests: requests,
                    partitioningPath: partitioning,
                    reformatted: requests.filter(r => r.reformat && r["mount-point"]).map(r => r["mount-point"]),
                }));
                next();
            }
        } catch (exception) {
            logError("atlas: applying mount points failed", exception?.message);
            setFailure(exception?.message || _("The assignment could not be used."));
        } finally {
            setBusy(false);
        }
    };
    continueRef.current = onContinue;

    return (
        <Step
          actions={(
              <Actions>
                  <Button variant="quiet" onClick={back}>{_("Back")}</Button>
                  <Spacer />
                  <Button variant="primary" arrow busy={busy} disabled={!valid} onClick={onContinue}>{_("Continue")}</Button>
              </Actions>
          )}
          id="encryption"
          index={index}
          lede={_("Say what each partition is for. Luma only formats the partitions you switch on, and never changes their size.")}
          panelRef={panelRef}
          title={_("Which partition goes where?")}
        >
            {!requests && !failure && <Loading>{_("Reading the partitions")}</Loading>}
            {rows.map((request, position) => {
                const device = devices[request["device-spec"]];
                const fileSystem = v(device?.formatData?.type) || _("no file system");
                const use = request["format-type"] === "swap" && !request["mount-point"] ? "swap" : (request["mount-point"] || "");
                const idBase = `mount-${request["device-spec"].replace(/\W/g, "-")}`;
                return (
                    <div className="install-group" key={request["device-spec"]} role="group" aria-labelledby={`${idBase}-name`}>
                        <p className="install-grouplabel" id={`${idBase}-name`}>
                            {dotJoin(v(device?.name), formatSize(v(device?.size)), fileSystem)}
                        </p>
                        <SelectField
                          dataFirst={position === 0}
                          id={`${idBase}-use`}
                          label={_("Use it as")}
                          onChange={value => update(request["device-spec"], { "mount-point": value })}
                          options={USES.map(use => ({ ...use, label: _(use.label) }))}
                          value={use}
                        />
                        {use && (
                            <SwitchRow
                              checked={!!request.reformat}
                              disabled={use === "/"}
                              id={`${idBase}-format`}
                              onChange={reformat => update(request["device-spec"], { reformat })}
                              subtitle={request.reformat ? _("Erases what is on this partition") : _("Keeps what is on this partition")}
                              title={_("Format it")}
                            />
                        )}
                    </div>
                );
            })}
            {reusedEfi && (
                <SwitchRow
                  checked={keepBootOrder}
                  id="keep-existing-default"
                  onChange={keep => {
                      invalidateAfter(index);
                      setReport(null);
                      setKeepBootOrder(keep);
                      setAnswers(current => ({ ...current, manualKeepBootOrder: keep }));
                  }}
                  subtitle={_("Luma will not replace your current startup selection.")}
                  title={_("Keep the current default operating system")}
                />
            )}
            {requests && rows.length === 0 && <Note>{_("This drive has no partitions Luma can use. Go back and pick another way.")}</Note>}
            {problems.length > 0 && <Warn plain={problems.join(" ")} />}
            {report?.errors.length > 0 && (
                <Warn live strong={_("Luma cannot use this assignment.")}>
                    <ul>{report.errors.map(message => <li key={message}>{message}</li>)}</ul>
                </Warn>
            )}
            {failure && <Warn live strong={_("Something went wrong.")} plain={failure} />}
        </Step>
    );
};
