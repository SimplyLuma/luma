# SPDX-License-Identifier: Apache-2.0
"""Android's app-format handler for the Luma installer.

Registered by /usr/share/luma/app-format-handlers/android.json. The installer
calls these functions only while this Mod is installed; it never imports
luma_android itself.
"""
from __future__ import annotations

import shutil
import subprocess

DESKTOP_PREFIX = "waydroid."
REVIEW_PROGRAM = "/usr/bin/luma-android-installer"


def desktop_id(record) -> str:
    return DESKTOP_PREFIX + str(record["package"]) + ".desktop"


def inspect(path, size, digest):
    from luma_installer.model import PackageReport
    from .apk import inspect_android_package, architecture_notice, processor_summary
    from .config import load_runtime_config
    value = inspect_android_package(path, load_runtime_config().apk_max_bytes)
    details = {"Metadata source": "Luma Android archive inspector", "Package kind": value.package_format,
               "Native processors": ", ".join(value.native_abis) or "No native libraries declared",
               "Processor compatibility": processor_summary(value.native_abis),
               "Signature": "Android verifies the signature during installation",
               "Permissions": "Manifest permission details are unavailable from this inspector"}
    title, icon, version = value.display_name, "application-x-executable", ""
    notice = architecture_notice(value.native_abis)
    if value.package_format in {"apk", "apks", "apkm", "xapk", "apkx"}:
        from luma_installer.apk_metadata import metadata_for_package
        try:
            metadata = metadata_for_package(path, digest)
            title, icon = metadata["label"] or title, metadata["icon"] or icon
            version = metadata["version"]
            if metadata["package"]:
                details["Package identifier"] = metadata["package"]
                if icon == "application-x-executable":
                    # An installed owner may already have rendered an
                    # adaptive icon that the static inspector cannot.
                    from luma_installer.workflow import installed_icon
                    icon = installed_icon({"format": "android",
                                           "package": metadata["package"], "icon": icon})
        except (OSError, ValueError, subprocess.SubprocessError):
            # Identification is optional; never prevent a validated install.
            pass
    return PackageReport(path, "android", title, "Android application", size, digest,
                         ", ".join(value.native_abis) or "universal", destination="Android application runtime",
                         icon=icon, details=details, version=version, warnings=(notice,) if notice else ())


def install(report, phase):
    from luma_installer.desktop import iter_records, safe_id
    from luma_installer.errors import InstallerError
    from luma_installer.workflow import installed_icon
    from .apk import inspect_android_package, stage_android_package, staged_package_root
    from .config import load_runtime_config
    from .engine import WaydroidEngine
    from .receipts import write_install_receipt
    config = load_runtime_config()
    inspection = inspect_android_package(report.path, config.apk_max_bytes)
    if inspection.sha256 != report.sha256: raise InstallerError("The package changed after review.")
    payloads = stage_android_package(report.path, inspection)
    try:
        phase("Prepare Android", 1/3)
        engine = WaydroidEngine(config.engine)
        engine.ensure_ready(config.multi_window, timeout=180, detached=True)
        before = {a.package: a for a in engine.applications()}
        phase("Install into Android", 1/3)
        engine.install_package(payloads, inspection.apk_entries)
        write_install_receipt(inspection, "installed")
        phase("Register", 2/3)
        after = {a.package: a for a in engine.applications()}
        package = (report.details.get("Package identifier")
                   or report.details.get("Application ID"))
        if package not in after:
            new = set(after) - set(before)
            if not new:
                # A repeated install of the same reviewed file is
                # still identifiable from its previous owner receipt.
                new = {str(r["package"]) for r in iter_records()
                       if r.get("format") == "android" and r.get("sha256") == report.sha256
                       and r.get("package") in after}
            if len(new) != 1:
                raise InstallerError("Android installed the package, but its application identity could not be resolved. Check Applications before retrying.")
            package = new.pop()
        name = after[package].name
        record = {"application_id": safe_id("android-" + package), "format": "android",
                  "package": package, "name": name, "sha256": report.sha256}
        record["icon"] = installed_icon({**record, "icon": report.icon})
        return record
    finally:
        shutil.rmtree(staged_package_root(payloads), ignore_errors=True)


def adopt(application_id, name):
    from luma_installer.desktop import safe_id
    from luma_installer.errors import InstallerError
    from .config import load_runtime_config
    from .engine import WaydroidEngine
    package = application_id[len(DESKTOP_PREFIX):-len(".desktop")]
    apps = WaydroidEngine(load_runtime_config().engine).applications_from_launchers()
    if package not in {a.package for a in apps}:
        raise InstallerError("Android could not locate this installed application.")
    return {"application_id": safe_id("android-" + package), "format": "android",
            "package": package, "name": name}


def removal_details(details):
    details["Removal"] = "Android removes the package and revokes its permissions"
    details["Keep data"] = "Android retains the app’s private data for a matching signed reinstall when Keep settings and data is enabled"


def remove(record, keep_data=True):
    from luma_installer.errors import InstallerError
    from .config import load_runtime_config
    from .engine import WaydroidEngine
    engine = WaydroidEngine(load_runtime_config().engine)
    package = str(record["package"])
    engine.remove(package, keep_data=keep_data)
    if package in {app.package for app in engine.applications()}:
        raise InstallerError("Android still reports this application as installed. Its record has been retained so removal can be retried.")


def launch_args(record):
    return ["luma-android", "launch", str(record["package"])]
