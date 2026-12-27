# Phone installer

Installs Luma on a phone that is connected with a USB cable: plug in, click, done. One engine runs in a web page over WebUSB (Chrome, Edge) and natively for Luma Imager.

| Folder | What |
|---|---|
| `core` | The engine: safety list, fastboot, recipe, signatures, states, sentences. No I/O. |
| `native` | `luma-phone-install`: USB through nusb, downloads through ureq. `--json` for Imager. |
| `web` | The same engine as WebAssembly; `page/host.js` does WebUSB and downloads. `page/index.html` is a bare test page, `page/demo` shows every state by name. |
| `publish` | `luma-phone-publish`: cuts an image into signed pieces, turns recipes into catalogue entries. |
| `recipes` | One per phone. |
| `pretend` | A phone that exists only in memory, with everything that can go wrong, and the tests. |
| `gadget` | The pretend phone as a real USB device, for a VM. |

## How it works

The computer speaks fastboot to the maker's bootloader, unlocks it, and starts Luma's helper from memory. The helper answers as a fastboot device again, takes the firmware from the phone's own Android, and writes Luma in pieces as they are downloaded. It reads everything back, then Luma starts.

The engine keeps no script. Each turn asks the phone what it is and what it already has, and does the next thing, so a pulled cable, a restart or a closed page need no path of their own.

## Safety

- `core/src/family.rs` is the only place that says what may be written. A `flash` command takes a `Writable`, and only that file makes one. There is no `erase`, no partition table and no lock command to send.
- A recipe narrows that list. One that names anything else is refused, signed or not.
- The catalogue, every chunk list and, through them, every byte are signed (minisign, the update-graph key). The signed comment says what a document is, so one can't stand in for another.
- Exactly one phone, held to its serial number, checked again before each erase or write.
- Whatever can be known before the unlock is asked before it, because the unlock erases: product, unlock ability, bootloader and radio version (they must belong to one release in the recipe), slot, partition sizes, battery. Where the bootloader doesn't tell the battery, or gives only a voltage that settles nothing, the person is asked to look. The helper checks all of it again before the erase.
- Everything small is downloaded and checked, and the server proven to do range requests, before the phone is changed.

On the Pixel 9 the computer writes no partition at all. The helper writes `userdata`; the installed Luma writes the boot slots during its first start and reports over the cable.

## Recipe

`phones[].install` in Imager's catalogue, version 1: `schema/install-recipe.schema.json`. The sources are `recipes/*.toml`; `luma-phone-publish recipes` adds digests, sizes and addresses from the release's files. Only `state = "ready"` runs, and only while the catalogue calls the phone `available`. `draft` is written down and never runs. `testing` is complete, but no real phone has been installed with it yet: only the native program runs it, with `--developer`. The web page has no such switch; it isn't compiled in.

`needs.releases` lists the Android versions the helper knows, each with the bootloader and the radio of the same release (`android-info.txt` in the maker's factory image). A new version is an entry here and a file in the helper; tests/joined compares them.

An old image is signed just as well as a new one. `luma-phone-publish recipes` therefore writes the build of every list it finds in DIR into the recipe as `min_build`, and installers take nothing older.

To add it to the catalogue: `imager/catalog.schema.json` gets `"install": {"$ref": "install-recipe.schema.json"}` as an optional property of `phone`, and `tools/build-imager-catalog.py` merges the output of `luma-phone-publish recipes` by `id`. Installers refuse a `version` they don't know, so a later version can use the same catalogue.

## Chunk list

`<image>.chunks.json` next to `<image>.img.zst`: `kind`, `version`, `image`, `build`, `file`, `bytes`, `compressed_bytes`, `sha256`, and `chunks[]` with `offset`, `length`, `compressed_length`, `sha256` (raw) and `compressed_sha256`. Each piece is one zstd frame of at most 32 MiB. Sign it with `minisign -S -t "luma-chunk-list image=<image> build=<build>"`; `cut` prints the comment.

    luma-phone-publish cut luma-aarch64-disk.sparse --image luma-aarch64 --build 20261226.1 --out release/

The server must answer range requests and, for the web page, allow the page's origin and the `Range` header (CORS).

## Demo

`web/page/demo/index.html` opens by double click and shows every step, question and end by name, for whoever draws the real page. It is recorded from the engine with the pretend phone:

    cargo run -p luma-pretend-phone --features bench --bin states -- web/page/demo

That also writes `states.md`, the same as a list. A test fails when the recording is old, and the code doesn't compile when a state is missing from it.

## Tests

    cargo test -p luma-phone-install -p luma-phone-publish
    cargo test -p luma-pretend-phone --features bench

The second one runs every kind of trouble at every moment something crosses the cable, on every phone, and then several at once. A Fairphone 6 that restarts by itself before Luma's first start is left out: it loses its modem settings whatever a computer does. It checks that nothing outside the list was sent or changed, that the installer doesn't understate what happened to the phone, and that a second run finishes the job.

`pretend/src/contract.rs` is the contract with the helper as one list of questions and answers. The pretend phone passes it in `cargo test`, the real helper in its VM (`luma-phone-install --contract DIR`, run by `src/luma-phone-helper/tests/joined`). Those tests also run the real program and the real page against the real helper, with cable, power, server and installer taken away in between.

Over emulated USB with the pretend phone, in a VM (KVM, virtiofsd, the host's kernel modules; nothing is loaded into the host):

    cargo build --release -p luma-phone-publish -p luma-pretend-usb
    cargo build --release -p luma-phone-install-native --features testing
    cargo build --release --target wasm32-unknown-unknown -p luma-phone-install-web --features testing
    wasm-bindgen --target web --out-dir site/pkg target/wasm32-unknown-unknown/release/luma_phone_install_web.wasm
    cp web/page/* site/
    tests/demo-release.sh target/release/luma-phone-publish site/release http://localhost:8000/release/
    tests/vm/run.sh ROOTFS SHARE /w/tests/vm/usb.sh /w/target/release /w/site

SHARE holds this folder's `tests`, the binaries and `site`, and appears as /w in the VM. ROOTFS is a directory with Chromium, busybox, kmod and udev. Without a VM, `luma-phone-publish serve site 8000` shows the page with a pretend phone inside it, and `luma-phone-install --pretend pixel-9` does the same in a terminal.

`--features testing` trusts a test key, runs every recipe, and sees only USB devices whose serial number starts with `PRETEND`. Never ship it.

## Why Rust

Measured with 32 MB downloads into an emulated USB device, Chromium 159:

| | MB/s |
|---|---|
| TypeScript engine, browser hashes | 265 to 271 |
| Rust engine, bytes stay in the browser's memory, browser hashes | 219 to 267 |
| Rust engine, bytes copied through WebAssembly and hashed there | 123 to 150 |
| Rust natively (nusb), high speed / super speed | 380 / 1340 |

A phone at USB 2 takes about 40 MB/s, so either language is fast enough. Rust gives Imager a 2.5 MB program without a JavaScript runtime, the page 145 kB (gzip), and one `cargo test` for the engine that both use. Large data never enters WebAssembly. Transfers are 1 MiB, four at a time: 16 KiB one by one reach 38 to 67 MB/s, and 16 MiB fail in Chromium on Linux.

## Open

- Two Android versions can share bootloader and radio. Then only Android itself knows which one it is; the last question names the build number to look for. The helper would find out after the unlock.
- Whether a Pixel 9 answers `battery-soc-ok`, `battery-voltage` and `version-baseband` isn't proven. Without the last one the installation stops before the unlock.
- WebUSB shows a page only the phones it was allowed to use, so a second phone is noticed there only if it was allowed too.
- Not tried: a real phone, Windows and its USB driver, macOS, ARM Linux.

## Third-party code

`LICENSES.md` lists every crate that gets built in. All permissive.
