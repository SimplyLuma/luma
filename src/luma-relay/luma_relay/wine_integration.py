from __future__ import annotations

from pathlib import Path

from . import inside
from .errors import RelayError


WINE_RUNTIME_ROOTS = (
    Path("/usr/lib64/wine-wow64/wine"),
    Path("/usr/lib/wine-wow64/wine"),
    Path("/usr/lib64/wine"),
    Path("/usr/lib/wine"),
)

BRIDGE_FILES = (
    ("x86_64-windows/luma_relay.dll", "drive_c/windows/system32/luma_relay.dll"),
    ("i386-windows/luma_relay.dll", "drive_c/windows/syswow64/luma_relay.dll"),
)


def wine_runtime_root() -> Path | None:
    for root in WINE_RUNTIME_ROOTS:
        if root.is_dir():
            return root
    return None


def built_in_notifications() -> bool:
    """Luma's own Wine (ARM) has the notification part in it: nothing to lay over it."""
    root = wine_runtime_root()
    return root is not None and all((root / relative).is_file() for relative in (
        "aarch64-windows/luma_relay.dll",
        "i386-windows/luma_relay.dll",
        "aarch64-unix/luma_relay.so",
    ))


def relay_bridge_root() -> Path | None:
    for root in WINE_RUNTIME_ROOTS:
        if all((root / relative).is_file() for relative in (
            "x86_64-windows/luma_relay.dll",
            "i386-windows/luma_relay.dll",
            "x86_64-unix/luma_relay.so",
        )):
            return root
    return None


def native_notification_files_available() -> bool:
    if built_in_notifications():
        return True
    explorer_root = Path("/usr/libexec/luma-relay/wine")
    if not all(
        (explorer_root / architecture / "explorer.exe").is_file()
        for architecture in ("x86_64-windows", "i386-windows")
    ):
        return False
    return relay_bridge_root() is not None


def sync_relay_bridge(capsule: Path) -> list[tuple[Path, Path]]:
    """Refresh trusted PE bridge files and return host-to-sandbox bindings."""
    root = relay_bridge_root()
    if root is None or not native_notification_files_available():
        return []
    for source_relative, prefix_relative in BRIDGE_FILES:
        try:
            with inside.plain(root / source_relative) as source, inside.enter(
                    capsule, f"prefix/{Path(prefix_relative).parent}") as folder:
                folder.write(Path(prefix_relative).name, source)
        except OSError as error:
            raise RelayError("Relay's private Windows environment is not structurally valid.") from error
    return relay_bridge_bindings(capsule)


def relay_bridge_bindings(capsule: Path) -> list[tuple[Path, Path]]:
    root = relay_bridge_root()
    if root is None:
        return []
    if not all(inside.is_file(capsule, f"prefix/{prefix_relative}") for _source, prefix_relative in BRIDGE_FILES):
        return []
    return [(root / source_relative, Path("/relay/prefix") / prefix_relative)
            for source_relative, prefix_relative in BRIDGE_FILES]
