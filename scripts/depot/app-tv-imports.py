# SPDX-License-Identifier: Apache-2.0
"""Import every TV presentation module a TV app bundles, on the runtime it runs on.

build-app.sh runs this inside the built app (flatpak-builder --run, the SDK the
app was built against: the published org.projectluma.Platform's toolkit and
platform kit). An app's TV presentation is loaded only when the TV posture is
reached, so a kit name or token the runtime does not have yet (a TV module newer
than the published runtime) would otherwise ship and fail on a television alone.

A TV app is one whose desktop entry opts into the TV home (X-Luma-TV=true); other
apps are skipped, whatever shared package they carry. A TV module is any bundled
Python module named `tv`, `tv_*` or `*_tv`. Each is imported; the first failure
is printed and the exit status is 1.

    python3 -c "$(cat scripts/depot/app-tv-imports.py)" [PREFIX]   (default /app)
"""
import configparser
import importlib
import pathlib
import sys
import traceback


def tv_app(prefix: pathlib.Path) -> str:
    """The desktop entry that opts into the TV home, or ''."""
    for entry in sorted((prefix / "share/applications").glob("*.desktop")):
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        parser.optionxform = str
        try:
            parser.read(entry, encoding="utf-8")
        except configparser.Error:
            continue
        if parser.get("Desktop Entry", "X-Luma-TV", fallback="").strip().lower() == "true":
            return entry.name
    return ""


def tv_modules(lib: pathlib.Path) -> list[tuple[pathlib.Path, str]]:
    found = []
    for root in sorted(lib.glob("python3*/site-packages")):
        for path in sorted(root.rglob("*.py")):
            stem = path.stem
            if stem == "tv" or stem.startswith("tv_") or stem.endswith("_tv"):
                parts = path.relative_to(root).with_suffix("").parts
                if all(part.isidentifier() for part in parts):
                    found.append((root, ".".join(parts)))
    return found


def main(argv: list[str]) -> int:
    prefix = pathlib.Path(argv[1] if len(argv) > 1 else "/app")
    entry = tv_app(prefix)
    if not entry:
        print("app-tv-imports: not a TV app (no X-Luma-TV=true); nothing to import")
        return 0
    modules = tv_modules(prefix / "lib")
    for root in dict.fromkeys(root for root, _name in modules):
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
    for _root, name in modules:
        try:
            importlib.import_module(name)
        except Exception:
            print(f"app-tv-imports: {name} ({entry}) does not import on this runtime:", file=sys.stderr)
            traceback.print_exc()
            return 1
        print(f"app-tv-imports: {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
