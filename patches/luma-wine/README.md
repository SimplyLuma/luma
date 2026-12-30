# luma-wine

Wine for ARM computers. Fedora builds none for aarch64 (rhbz#2339001).

- Wine runs natively. An ARM64 program runs as it is; of an x86 or x86-64
  program only its own code is translated, by the FEX libraries in
  `fex-emu-wine`. The parts of Wine such a program calls are ARM code.
- `--enable-archs=arm64ec,aarch64,i386`: ARM64X libraries for ARM64 and x86-64
  programs in one file, a second set for x86.
- The Windows half is built with Fedora's clang and lld. FEX's libraries are C++
  and need the llvm-mingw toolchain FEX names, which Fedora does not have.
- `sources.txt` pins every upstream file by sha256.

| Patch | From | Why |
|---|---|---|
| `0001` | Luma | tray balloons become desktop notifications; `../wine/0001` for this Wine |
| `0002` | bylaws/wine `upstream-arm64ec`, rebased by lacamar/wine-arm64ec-rpm | loads FEX's libraries by default; suspend, image and memory queries FEX asks for; x86-64 Mono for ARM64EC |
| `0003`, `0004` | lacamar/wine-arm64ec-rpm | translator ready before the first translated call; no fault inside the fault handler |
| `0005` | Luma | the ARM libraries without 300 MB of padding |
| `0006` | Luma | the web part is fetched without a question |
| `0007` | Luma | Chromium's sandbox finds the ARM64 syscall functions it expects; Electron programs need no `--no-sandbox` |
| `0008` | Luma | installers of Electron programs ask PowerShell whether the program is running; the answer is no |
| `0009` | Luma | no white edge around windows with their own title bar |
| `0010` | Luma | the server survives a program that ends its own console |

`varargs-exit-thunk.S` is linked into every ARM64EC library in place of what
clang 22 makes for calls of functions with any number of arguments: those lost
every argument after the fourth when the function was imported delayed. Without
it a second Discord in one session never opened. It goes when clang is right.

`make-template.py` runs `wineboot` once at build time and turns its copies of
Wine's libraries into links. luma-relay copies that environment for each program.

`luma-wine-mono` is the Wine project's own release of Wine Mono (.NET Framework),
unpacked, 191 MB. `luma-start-arm64.exe` starts a program as an ordinary user;
luma-relay has its source.

Left out: Gecko (web parts), fetched when a program needs it; scanners, cameras
over USB, OpenCL and packet capture; every binfmt rule
and menu entry. When Fedora ships an aarch64 Wine, this package goes.
