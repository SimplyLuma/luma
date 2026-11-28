# SPDX-License-Identifier: Apache-2.0
"""Import every TV presentation module an app bundles, on the runtime it runs on.

build-app.sh runs this inside the built app (flatpak-builder --run, the SDK the
app was built against: the published org.projectluma.Platform's toolkit and
platform kit). An app's TV presentation is loaded only when the TV posture is
reached, so a kit name or token the runtime does not have yet (a TV module newer
than the published runtime) would otherwise ship and fail on a television alone.

A TV module is any bundled Python module named `tv`, `tv_*` or `*_tv`. Each is
imported; the first failure is printed and the exit status is 1.

    python3 -c "$(cat scripts/depot/app-tv-imports.py)" [LIB_DIR]   (default /app/lib)
"""
import importlib
import pathlib
import sys
import traceback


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
    lib = pathlib.Path(argv[1] if len(argv) > 1 else "/app/lib")
    modules = tv_modules(lib)
    for root in dict.fromkeys(root for root, _name in modules):
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
    for _root, name in modules:
        try:
            importlib.import_module(name)
        except Exception:
            print(f"app-tv-imports: {name} does not import on this runtime:", file=sys.stderr)
            traceback.print_exc()
            return 1
        print(f"app-tv-imports: {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
