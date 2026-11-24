# ADR-052: One application model for every package format

- **Status:** Accepted
- **Date:** 2026-11-20
- **Owner:** Project Luma
- **Review basis:** the installer, launcher and install-command sources on main; Flatpak, OSTree, snap, AppImage, Steam Linux Runtime, Landlock, SELinux and systemd documentation as of November 2026; three independent adversarial reviews (application compatibility, mechanisms, history and outlook)
- **Revisit trigger:** a format the model cannot hold, or a kernel or systemd mechanism that replaces one named here
- **Extends:** ADR-050 (universal packages). **Replaces for applications:** ADR-038 (`dnf install` adds packages to the system image)
- **Amended:** 2026-11-24 (Amendment 1): plan for steps 4 and 5: the application folder, the dispatcher, workspaces, install-script capture, system modules, the one list, order of work and gates.

## User problem

Linux has one stable interface, the kernel, and no stable userland. Every package format is a different answer to that, and each brings its own install location, update path, sandbox and permission rules. On Luma today the format decides how an application behaves:

| Arrives as | Today | Weakness |
| --- | --- | --- |
| Flatpak (Depot, Flathub) | Flatpak runtime and sandbox | Permissions are whatever the packager declared |
| `.deb`, `.rpm` file | One podman image per application | 0.5–2.3 GB each; libraries frozen at install; no update source |
| `sudo dnf install`, `sudo apt install` | Layered into the system image | Full trust; files spread through `/usr` and `/etc`; `apt` names are translated to Fedora's |
| AppImage, archive | Unpacked, run on the host `/usr` in a namespace | Depends on host libraries matching |
| snap | snapd | Confinement is degraded without AppArmor; a second store and daemon |

A person cannot say where an application lives, what it can reach, how it updates or what removing it leaves behind without knowing which of these it was. The sandboxes that exist also leak: a capsule today can read the whole keyring, record through the raw PipeWire socket, drive other windows through the accessibility bus and, on X11, watch every other X11 application.

## Constraints

- A package only runs reliably on the userland it was built against. Copying libraries between userlands fails on version mismatches; merging packages into the host allows one distribution only and no clean removal.
- Commands and habits must keep working and must not surprise: `apt install` gives a Debian or Ubuntu package, never a silent substitute.
- Command-line software composes. A compiler, its headers, a language runtime and its packages must see each other.
- Graphics drivers belong to the device, not to the application's userland: an old userland's Mesa cannot drive new hardware, and NVIDIA's libraries must match the loaded kernel module exactly.
- A prompt that blocks an application hangs its window, and toolkits probe folders at start. Landlock rules never widen; autofs and EROFS cannot be mounted from a user namespace.
- No application may work worse after a change than before it.

## Decision

A package format is a way an application arrives. It is not a way it runs. Everything installed is one of three things, and each has one set of rules.

### 1. Applications

1. **One object.** An application is one read-only, versioned tree, one record, and one data folder per person. The record names its origin, its userland, what it may reach and what it exports. Nothing is written anywhere else, and removal deletes the tree and, by choice, the data.
2. **Its own userland, exactly.** The tree is built by its distribution's own package manager (`apt`, `dnf`, `pacman`, `zypper`) in a build sandbox, from that distribution's signed repositories. It holds the release's required set, the application's dependency closure, a recorded desktop baseline (graphics and sound loaders, the toolkit's Wayland plugin, the person's locale) and any library the application's own programs load but its package does not declare. Maintainer scripts and triggers run there, once. Luma hosts no base images. The record keeps the resolved package list and the baseline version.
3. **One store.** Trees are commits in an OSTree repository, checked out as read-only hard links, as Flatpak does. Every file is stored once however many applications contain it, and shared in memory. No privileged mount service is needed. composefs can replace the checkout later without changing the model.
4. **One launcher.** Starting an application assembles a namespace with bubblewrap: its tree as the root, its data folder as home, the session's display, sound, portals, input method, fonts and theme. No container engine runs at launch. Nested user namespaces stay allowed, as Chromium's sandbox needs them.
5. **Graphics come from the device.** Every tree gets the device's graphics drivers in place of its own: Luma builds current Mesa for each supported userland and binds the host's NVIDIA libraries, both moving in step with the system image. Importing host drivers the way Steam Linux Runtime does is the fallback for userlands Luma does not build for; it replaces the tree's C library with the device's, so the record says when it is in use.
6. **Supported userlands.** Luma Platform and the freedesktop runtimes (as Flatpaks); Debian stable and oldstable; Ubuntu LTS releases in standard support; Fedora current and previous; Enterprise Linux 9 and 10; openSUSE; Arch as a dated snapshot that moves atomically with its applications. 32-bit libraries are part of a userland where its distribution has them. On aarch64, an x86_64-only application runs on an x86_64 userland under FEX and is labelled; a native build is always preferred. Adding a userland is data, not design.
7. **Updates.** Each application is re-resolved against its repositories on a schedule; a changed package set builds a new tree. The new tree is started once in a hidden test, replaces the old one only between runs, and the previous tree is kept for rollback. A repository a package adds is recorded as part of its origin. People can hold an application. Applications that update themselves get a writable versioned layer and keep doing so. When a userland leaves upstream support, its applications are rebuilt on the next release if they resolve and start there; the rest are marked as no longer receiving security fixes.
8. **Add-ons.** A package that extends an installed application (plugins, language packs, codecs for one player) is added to that application's tree. Fonts and system-wide codecs install for the whole device.

### 2. Permissions

One system, enforced by Luma, for every format. A package's own declarations are a request shown at install, not a grant.

1. **Never, for any application:** keys (SSH, GPG), the keyring beyond its own entries, browser profiles, password stores, other applications' data, and the hidden files that run at sign-in. An application has its own private space for hidden files.
2. **Files, at one of three levels,** chosen at install from what the application is and shown on the install sheet: the file chooser only (the default; the chooser reaches anything); named folders (a music player has Music, a photo editor Pictures, an office suite Documents); or all files (file managers, sync and backup clients, anything that declares it). The level is changed in Settings and applies while the application runs.
3. **Nothing is hidden and nothing blocks.** Every folder in the home folder is visible to the application at its real path. One it may not use refuses access with a permission error, never an empty folder. Luma sees the refusal and offers the grant quietly, once per folder; the application is never suspended waiting for an answer.
4. **Documents never hide in application data.** A visible file an application saves at the top of its home belongs to the real home folder. Removal lists any documents left in the data folder before deleting it.
5. **Devices.** Camera, microphone, location, screen capture and USB go through portals. PipeWire access is restricted per client; raw device nodes are absent until granted. A package's own udev rules become a device request shown at install (controllers, lighting, serial, HID).
6. **Between applications.** Open-with, share, drag and drop and browser-to-application native messaging go through a broker, so a password manager and a browser work together without either reading the other's data.
7. **Session.** Each X11 application gets its own X server; Wayland clients are tagged with their identity; the accessibility bus and D-Bus are filtered per application; abstract sockets and signals are scoped. Network is on by default and switchable. Background running and start at sign-in are visible and switchable.
8. **Identity.** Every application runs under its own allocated SELinux category pair and its own systemd scope. Luma's portal identifies it from those, so permissions, the tray, resource use and network use are always attributed to an application.

### 3. Workspaces

Command-line tools, libraries, development packages and language runtimes are not applications. They live in a workspace: one shared, mutable userland per distribution, kept in the same store, with the real home folder and working directory. A workspace cannot change the system and never sees the keyring, browser profiles or application data. Commands it provides are exported to `PATH`. Development applications (editors, IDEs, terminals) run in a workspace so they reach its tools, `~/.ssh` and `~/.gitconfig`. Homebrew and Nix are workspaces with their own prefix. `pip`, `npm -g`, `cargo install` and `go install` write to their usual places in the home folder and are listed.

### 4. System modules

Anything that must change the system is a separate, named class, listed apart from applications and removable in one step:

- kernel modules and drivers: built and signed by Luma, or refused with a plain reason;
- services (VPN clients, container engines, sync daemons that need root): run as portable services on their own userland with declared privileges;
- printer and scanner drivers: Printer Applications.

`dnf install` changes the system image only for these.

### 5. The front door

1. Opening a package file, Depot, and the `apt`, `dnf`, `pacman`, `zypper`, `flatpak`, `snap` and `brew` commands all reach one dispatcher. It decides which of the three classes the request is, and the real package manager does the work on the right userland, so output and scripted use (`apt-get -y`, `dpkg -s`, `rpm -q`) stay genuine. Queries are answered from wherever the package lives.
2. No silent substitution. A command installs from its own ecosystem. When the same application is in Depot the dispatcher says so in one line and continues. When a name is not in the distribution but a vendor publishes it, the dispatcher names the vendor source and asks.
3. Install scripts (`curl | sh`, `.run`) are captured: what they would install becomes an application or workspace change, and steps that need the system become a system-module offer.
4. Origin is recorded and shown for everything. Names that map to vendor sources come from a signed list; publishers can be verified and revoked.

### 6. One list

Settings shows every application, workspace and system module the same way: origin, size, what it may reach, what it has used, updates, and Remove.

## What each format becomes

| Arrives as | Result | Change from today |
| --- | --- | --- |
| Depot and Flathub Flatpak | Stays a Flatpak on disk | `home` and `host` requests become a Luma file level; protected paths are always excluded; nothing is redirected to temporary storage |
| `.deb` with a window, `apt install` of an application | Application on Debian or Ubuntu, chosen from its dependencies | No podman image; no name translation |
| `.rpm` with a window, `dnf install` of an application | Application on Fedora, Enterprise Linux or openSUSE | No system-image layering |
| Command-line and development packages | Workspace | Tools see each other |
| AppImage, archive | Application on the newest userland that satisfies it | No dependence on the host `/usr`; update source from embedded update information where present |
| snap | Resolver prefers the same application from its vendor or Flathub and says so; snapd stays for the rest | Conversion is optional and last |
| Android, Windows | The same contract through their own runtimes | Listed and governed the same way |

## Alternatives rejected

- **Convert everything to Flatpak on one runtime.** Breaks whenever copied libraries disagree with the runtime; the `/app` prefix does not fit packages built for `/usr`.
- **Install into the host.** One distribution only, full trust, no clean removal.
- **Shared base image plus a thin layer per application.** The layer carries a copy of the package database and trigger caches that goes stale when the base changes, and Luma would have to build and host every base. File-level sharing gives the same disk use without either.
- **composefs with a privileged mount service, now.** Not mountable from a user namespace and still marked experimental by its users; OSTree checkouts do the job today.
- **Blocking prompts at first access.** Hang windows at start and train people to allow.
- **A store that rebuilds binaries (Nix), a virtual machine per distribution, one container image per application.** Third-party binaries cannot be rebuilt; virtual machines integrate poorly; images are heavy and never updated. Today's capsules remain as the fallback.

## Tradeoffs

- The first windowed application on a release costs about 165 MB of download and 530–610 MB on disk (minimal root 115 MB, the rest graphics, sound and toolkit); later ones on the same release share it. Nothing is shared across releases, so each release in use pays this once. Measured on seven applications: 8.4 GB as capsules, 5.75 GB in the store. Phones show the cost before installing and collect unused files.
- Luma owns current graphics drivers for each supported userland, the build sandbox, the dispatcher, the broker and the SELinux policy. It does not own distribution security fixes; it owns delivering them and saying when they stop.
- An all-files application can read a person's documents. It cannot read keys, sessions or other applications' data, cannot persist at sign-in and cannot change the system.
- Workspaces are trusted with the home folder, as a developer's shell always has been. They are the place to watch as software agents install tools on a person's behalf.
- Snap conversion without snapd means implementing its interfaces and hooks. It may never be worth doing.

## Order of work

1. Close the leaks in today's launcher (keyring, PipeWire, accessibility bus, X11, category allocation). Security refresh, launch test and rollback for the capsules that exist. The single list.
2. The store, per-application userlands, the launcher and device graphics; move existing capsules across.
3. Permissions for every format: levels, refusal and quiet offer, devices, the broker, portal identity.
4. Workspaces and the dispatcher behind every command; install-script capture.
5. System modules.
6. More userlands, x86_64 on aarch64, snap conversion.

Each step ships only when the application matrix passes on both architectures: install, start, update, roll back and remove for every format, on Intel, AMD, NVIDIA and the ARM devices, with a check that removal leaves no files. An application that fails the new path stays on the old one.

## Amendment 1 (2026-11-24): steps 4 and 5

Steps 1–3 are on main: the session boundary, the store with per-application userlands and the bubblewrap launcher (installer 1.luma.104, #518), and permissions for every format (#534, with the Settings pages in #537). Package files opened in Valet go to the store; the podman capsule is the fallback. The commands people type do not: `dnf`, `yum` and `rpm -i` still layer into the system image, and `apt` still translates Debian names to Fedora's and layers those (ADR-038, `src/luma-install-commands`). This amendment plans the rest of the front door (step 4) and system modules (step 5). It changes no earlier decision except where it says so.

### Goal and rules

Any `.deb` or `.rpm`, whether opened as a file, picked in Depot, installed with `sudo apt install`, `sudo dnf install` or a `curl | sh` script, installs and runs as a Luma application: in its own folder, sandboxed, under the same permissions as everything else, on x86_64 and aarch64.

1. **Same outcome.** A command installs from its own ecosystem, with that ecosystem's tool doing the work and printing its own output. Luma's own lines go to standard error, start with `Luma:`, and never replace the tool's lines. Nothing is substituted silently; where a substitution is the only working answer (a Luma-built kernel module, below), it is announced and, when interactive, asked.
2. **Nothing gets worse.** Every sub-step has a fallback to today's behaviour for the request it cannot complete, and says which one it took and why. A sub-step that fails its gate does not ship.
3. **One object per thing installed.** Application, workspace, system module: each has one folder or one image, one record, one entry in the list, one Remove.

### 1. The application folder

#### On disk

Today a store application is spread over eight places: the store repository and checkouts (`~/.local/share/luma/apps/{repo,checkouts}`), the kept package file (`apps/packages/<sha256>`), the record (`~/.local/share/luma/installer/applications/<id>.json`), the data folder (`~/.local/share/luma/apps-data/<id>`, or `installer/data/<sha256>` for capsules), the launcher (`~/.local/share/applications`), icons (`~/.local/share/icons/hicolor`), a command shim (`~/.local/bin`) and the build log (`~/.local/state/luma/app-builds`).

After step 4.0 every application is one folder:

```
~/.local/share/luma/apps/<id>/
  record.json     origin, userland, resolved packages, baseline, sources, permissions summary, exports, state
  tree/           the composed checkout the launcher mounts read-only (hard links into the store)
  data/           the application's home (container_file_t with its category pair)
  exports/        launcher, icons, MIME and URL handlers, D-Bus service files, command shims
  package/        the package file it was installed from, when one is needed to rebuild
  log/            the last build log
~/.local/share/luma/apps/.store/repo        the shared OSTree repository (objects stored once)
~/.local/share/luma/apps/.exports/          one link farm over every app's exports/
```

- `tree/` holds the files as hard links, so the folder really contains the application while the store keeps one copy of each file. Its size is shown as "own" and "shared" (`Store.listing`), never as a plain `du`.
- A new tree is composed beside the old one and swapped in with one `renameat2(RENAME_EXCHANGE)` between runs, as `store_refresh` does today. The previous commit stays in the store for rollback; it is not a folder.
- `.exports/share` is one entry in `XDG_DATA_DIRS` and `.exports/bin` one entry in `PATH`, added by a user environment generator (the pattern of `61-luma-live-exports`). Nothing is written to `~/.local/share/applications` or `~/.local/bin` any more, so the person's own files there are never shadowed or touched. The farm is rebuilt from the records; a dangling link is a bug the gate looks for.
- Capsules (the fallback) and AppImages that run from their file get the same folder; `tree/` is absent, `record.json` names the image or file.
- `restorecon` without `-F` changes only the type, so the per-application categories on `data/` survive a relabel. The file-context rules from #518 move with the paths.

The store stays per person. Luma has one person per device (no Guest), the rootless build is proven, and a system store would put a privileged service in every install. The cost is the one step 2 found: a person (or a tool running as them) can change the store's file modes and corrupt what trees mean. `Store.verify` (fsck) runs before every compose and weekly; a failed object is pulled again from its source. Commands run with `sudo` act for the person who ran `sudo` (section 2). System modules are system-wide and live outside the home (section 5).

#### As a person sees it

- **Settings → Apps** (the one list) shows the application with origin, size (own and shared), permissions, updates, and Remove. "Show files" opens the folder.
- **Files** shows an "Applications" location: one entry per installed application, by name and icon, opening `~/.local/share/luma/apps/<id>/`. `data/` is shown as "Data"; `tree/` is read-only. Nothing is added to the visible home folder.
- **Terminal**: `luma-appctl where <name>` prints the folder.
- Other applications never see these folders: hidden folders are never mounted into a sandbox (#534), and all-files access excludes other applications' data.

#### Removal

Remove deletes `~/.local/share/luma/apps/<id>/` except `data/`, deletes the refs, prunes unreachable objects, and rebuilds the link farm. Data goes by choice: removal lists documents found in `data/` first (ADR Permissions 4). Kept data leaves the folder holding only `data/` and a record with `state: removed`, listed under "Kept data" with its size and a Delete. The gate is the zero-leftover listing step 2b used (`~`, `/run/user/<uid>`, `/tmp`, `/var/tmp` before install and after removal).

#### Migration

`luma-app-migrate.timer` (step 2b) gains one move per application: rename the repository to `.store/repo` (same file system, instant), compose `tree/` from the current ref, move the record, data (`apps-data/<id>` or `installer/data/<sha256>`), kept package and log into the folder, write `exports/`, remove the old launcher, icons and shim only if they carry Luma's marker. Every move is a rename on one file system or is not done. A move that fails leaves everything where it was and records why; the application keeps working from the old paths, which the launcher still reads until 4.0's gate passes on every record kind.

### 2. The dispatcher

#### How each command reaches it

| Command | Today | After |
| --- | --- | --- |
| `apt`, `apt-get` | `/usr/bin/apt` translates to Fedora names and runs Luma's `dnf` | `/usr/bin/apt`, `apt-get`, `apt-cache`, `apt-mark`, `add-apt-repository` are the dispatcher; the work is done by the real apt of the target release, inside the tree or workspace it changes |
| `dpkg -i FILE`, `dpkg -s/-l/-L`, `dpkg-query` | not present | `/usr/bin/dpkg`, `dpkg-query`: installs go through the dispatcher as `apt install ./FILE`; queries run the real `dpkg-query --admindir=` of wherever the package lives |
| `dnf`, `yum` | Luma's front end; installs layer with rpm-ostree, live | same front end, classifies first: applications to the store, command-line packages to the Fedora workspace, system modules layered as today |
| `rpm -i/-U FILE` | `/usr/local/bin/rpm` shim → `dnf install -y FILE` (layered) | same shim → `dnf install ./FILE` through the classifier |
| `rpm -q…` | real rpm on the system image | real rpm on the system image, then on the Fedora workspace and on application trees whose top-level package matches (below) |
| `pacman`, `zypper` | not present | dispatcher shims; Arch (dated snapshot) and openSUSE userlands when their bootstrap lands (4.5); until then one line and the tool's own failure code |
| `flatpak` | real flatpak, Flathub configured | unchanged. Luma watches flatpak's own `.changed` stamp in each installation to list, record origin and apply the file level; no wrapper |
| `snap` | snapd | unchanged; `snap install` installs the snap. One line names the same application in Depot or Flathub when it is there. Snaps are listed with snapd's interfaces shown read-only, and the list says confinement is limited on Luma (no AppArmor) |
| `brew`, `nix` | whatever the installer did | registered as workspaces (section 3) |
| Opening a `.deb`/`.rpm` | Valet → store (capsule fallback) | Valet → the same classifier as the commands, so a command-line `.deb` opened in Files lands in the workspace and a system module is offered as one |
| `.run`, `curl \| sh` | runs on the host, writes `/opt`, `/usr/local`, `/etc` | section 4 |

Inside toolbox, distrobox, podman containers and any root that is not the booted image, none of this applies: the shims check `/run/ostree-booted` and the mount namespace, as the `rpm` shim does today, and the container's own tools run. `LUMA_APT_PASSTHROUGH=1` and `LUMA_DNF_PASSTHROUGH=1` hand a command to today's behaviour unchanged; `dnf5` stays the real dnf5 on the image.

#### Who it acts for

The real tools need root, so the dispatcher does too, with the same message and exit code the tool prints without it. Under `sudo` or `pkexec` it acts for `SUDO_UID`/`PKEXEC_UID`: the work runs as that person, in their store, through their user manager. Run as root with no invoking person (a root SSH login, a system unit), it installs system modules only and refuses the rest with one line and the tool's failure code. The first-login setup and the image build never call it.

#### Classification

The dispatcher fetches the requested packages with the real tool first (`apt-get install --download-only` in the default workspace's release, `dnf5 download --resolve`, or the given file), reads their control data and file lists, and decides per top-level package, in this order:

1. **System module** if any package in the request's new set ships: kernel modules or DKMS sources (`/lib/modules`, `/usr/lib/modules`, `/usr/src/*/dkms.conf`, `akmod-*`, `*-dkms`); a system service that runs as root (a unit under `/lib/systemd/system` or `/usr/lib/systemd/system` that the package enables, with no `User=` or `DynamicUser=`); PAM, NSS or polkit modules; CUPS filters, backends or PPDs; SANE backends; firmware; for the rpm family, a login shell (an `/etc/shells` entry); a desktop environment or display manager.
2. **Application** if it ships a launcher in `/usr/share/applications` that is not `NoDisplay=true` and whose `Exec` runs a program from the package.
3. **Development application** if it is an application whose launcher's categories include `Development`, `IDE` or `TerminalEmulator`, or it is on Luma's signed list (editors and IDEs that are not so categorised). It is placed in a workspace (section 3).
4. **Workspace** otherwise: command-line tools, libraries, `-dev`/`-devel` packages, language runtimes, documentation.
5. **Fonts and system-wide codecs** (`fonts-*`, `*-fonts`, GStreamer and FFmpeg plugin packages with no launcher) install for the whole device into `/var/lib/luma/fonts` and the codec layer, as ADR Applications 8 says.

Hard cases:

| Case | Rule |
| --- | --- |
| Package with a window and commands (`code`, `gimp`, `blender`, `vlc`) | Application. Its programs in `/usr/bin` are exported as commands that start in the application's sandbox. Paths named on the command line are granted for that run, as a file-chooser pick is. A development application exports into its workspace instead. |
| Electron applications with a `/usr/bin` link (`discord`, `obsidian`, `slack`) | The link that leads to the launcher's own program is the launcher, exported as a command; any other program is exported as the application's command. |
| IDE that pulls `-dev` packages (`code` with `build-essential`, an IDE `.deb` depending on `libgtk-3-dev`) | The IDE is a development application, so it and its dependencies install into the workspace of its family; the `-dev` packages are where the compiler is. Existing store installs of development applications (VS Code since 2b) move to the workspace with their settings moved from `data/` to the real home, only when the home has none. |
| Application with a root service (VPN clients, `tailscale`, `mullvad-vpn`) | Split: the window is an application, the service is a system module offered in the same transaction, one entry in the list for both, one Remove. Refused service = the application installs and says what will not work. |
| User services (`/usr/lib/systemd/user`, `syncthing`) | Stay with their application or workspace; running at sign-in is the "start at sign-in" permission (ADR Permissions 7). |
| Kernel modules and DKMS (`nvidia-driver`, `akmod-nvidia`, `v4l2loopback-dkms`, `virtualbox-dkms`) | Never built on the device. Section 5: Luma's signed build of the same module, announced and asked, or refused with a plain reason. |
| Packages that only add a repository (`epel-release`, `rpmfusion-*-release`, `packages-microsoft-prod.deb`, `add-apt-repository ppa:…`) | Become a source of the target release: recorded, listed under that workspace or release, removable; nothing else is installed. |
| Packages that add a repository as a side effect (Chrome, VS Code) | Recorded as the application's update source, as 2b does. |
| Meta-packages (`build-essential`, `ubuntu-restricted-extras`, `@development-tools`) | Each member is classified on its own; the meta-package is recorded with what it brought. `apt remove` of it does what apt does (removes the meta only); `apt autoremove` also offers applications that came only through it. Desktop-environment metas (`kde-standard`, `xfce4`) are refused: a desktop is a Luma Mod (ADR-012), not an application. |
| `apt install ./x.deb` vs `apt install x` | A path is classified from the file and built from it; a name is resolved in the default release (section 7, open decision 1) or the release named with `-t`. |
| `dpkg -i x.deb` | Handled as `apt install ./x.deb`; dependencies are resolved, which plain dpkg would leave broken. One `Luma:` line says so. A following `apt -f install` finds nothing to do and exits 0. |
| Login shells (`zsh`, `fish`) | A login shell must run with the image's commands, so it cannot live in a workspace. `dnf install zsh` layers it, as today. `apt install zsh` installs Debian's zsh in the workspace as a command; `chsh` to it is refused by `chsh` (it is not in `/etc/shells`), and one line names `sudo dnf install zsh` for a login shell. |
| The same name is already on the image (`apt install git` where the image has git) | Installed in the workspace as asked; not exported, because the image's command stays first on `PATH`. One line names both paths. |
| A name the release does not have but a vendor publishes (signed list) | Interactive: the dispatcher names the vendor source and asks. Non-interactive or `-y`: the real tool's "not found" and exit code, plus one line naming the source and the command that adds it. `-y` never adds a source. |
| The same application is in Depot | One line saying so; the command continues. |

A package the classifier cannot place (no rule matches cleanly, or the rules disagree within one package) goes to today's path for that request, with the reason.

#### Genuine output

- **Workspace changes** are the real apt, dnf, pacman or zypper running in the workspace root with the person's terminal as its terminal: the same table, questions, `debconf` prompts (licence screens included), progress and errors.
- **Applications** are built by the real tool in the application's own root, on top of the release's base and baseline commits (step 2b). The table it prints lists what the application adds beyond that base, which is close to what the same command prints on a desktop install of that release. The first application on a release also prepares the base; that is one `Luma:` line with its size ("preparing Ubuntu 24.04 for applications, 165 MB download, once"), not a page of bootstrap output.
- **System modules** print the real dnf5/rpm-ostree output for the layering, as today.
- `-y`, `-q`, `-qq`, `--assume-no`, `--no-install-recommends`, `-o`, `DEBIAN_FRONTEND=noninteractive` and `--setopt` reach the real tool unchanged. A Luma question that the tool would not ask is never asked when standard input is not a terminal; the default is the tool's own outcome.
- Dockerfile-style scripts on the host (`apt-get update && apt-get install -y curl git build-essential`) run to completion without a terminal: workspace for all three, exit 0. Inside a container nothing is intercepted.

#### Queries

`dpkg -s NAME`, `dpkg -l`, `dpkg -L`, `apt list --installed`, `apt policy`, `rpm -q NAME`, `rpm -qa`, `dnf list --installed` answer from wherever the package lives, with the real query tool pointed at that database (`dpkg-query --admindir=`, `rpm --root`/`--dbpath`):

1. the system image (rpm family only);
2. the default workspace of that family, then other workspaces;
3. applications whose top-level package is NAME.

Packages that are only dependencies inside an application tree are not "installed" for queries: they are not on the person's system. Listings that cover several databases run the real tool once per database and print the results one after another; each line keeps the tool's own format. `dpkg -s google-chrome-stable` answers "installed" from Chrome's tree, so scripts that check before installing keep working.

#### Exit codes

The real tool's, always: apt 100 on failure, dnf5 1, dpkg 1, rpm the number of failed packages. A dispatcher refusal uses the tool's failure code. A transaction split across classes (an application plus a workspace change) exits non-zero if any part failed, and says which parts were done.

#### Sources added by hand

Guides write `/etc/apt/sources.list.d/*.list`, `/etc/apt/keyrings/*` and `/usr/share/keyrings/*`, and `.repo` files in `/etc/yum.repos.d`. `/etc/apt` on the image is a real directory the dispatcher reads: entries there are bound read-only into the default apt workspace and every apt build at transaction time, so `apt update` uses them as on Debian. `/usr/share/keyrings` is read-only on an image, so `gpg --dearmor -o /usr/share/keyrings/x.gpg` fails today; the image moves the keyrings it ships to `/usr/lib/luma/keyrings` and makes `/usr/share/keyrings` a link to the writable `/var/lib/luma/keyrings`, filled from there at boot. `/etc/yum.repos.d` is already the image's and the Fedora workspace's.

Guides also write the suite from `/etc/os-release` (`$VERSION_CODENAME`, `$UBUNTU_CODENAME`, `lsb_release -cs`) and the distribution from `$ID`. Luma's `os-release` has neither codename and `ID=luma`, so those lines come out empty or wrong and the real apt fails on them. When that happens the dispatcher names the entry and, interactively, offers to set the suite to the workspace's release. Open decision 2 covers the rest.

### 3. Workspaces

1. **One mutable userland per release in use**: `~/.local/share/luma/workspaces/<release>/` with `root/` (an ordinary directory, not a hard-link checkout, because the package manager rewrites files in place), `record.json`, `exports/`. The first workspace of a family is created at the first command that needs it (Debian 13 minimal root: 31 MB download, about 115 MB on disk, plus package indexes) and announced in one line.
2. **Changes** run the release's own tool in a build sandbox where the person's user is mapped to root (`unshare --map-auto`, as `closure` builds today), against `root/`. Commands started later see the change at once; so do running shells. Transactions are serialised by the tool's own lock. After each transaction the root is committed to the store as `workspace/<release>/<arch>` with the previous commit kept, so `luma-appctl rollback` can restore it (applies to commands started afterwards). If committing a whole root after each transaction costs more than the gate allows (below), snapshots are taken only before upgrades and removals and the list says so.
3. **Running** a workspace command: `bwrap` with `root/` read-only as `/`, the real home folder at its real path except the never-list (keyring, browser profiles, password stores, applications' data folders, `~/.local/share/luma`), `~/.ssh` and `~/.gitconfig` visible, the SSH agent socket, the working directory, the host's PID namespace (so `htop`, `gdb`, `strace` see processes), the host network, `/dev` and `/sys` as the person sees them, the system bus (polkit decides), the session bus through the proxy, and the same keyring broker applications get: a workspace keeps its own Secret Service items (`gh`, `git-credential-libsecret`) and cannot read others. It never sees the image's `/usr` or `/etc` and cannot change the system. Under `sudo`, a workspace command runs as real root with the same view plus writable `/sys` and `/dev`; that is full trust, as `sudo` is everywhere, and the sandbox only keeps the image out of reach by accident, not against intent.
4. **Exports.** Every program in the workspace's `/usr/bin`, `/usr/sbin` and `/usr/local/bin` gets a shim in `~/.local/share/luma/workspaces/.exports/bin`, which is on `PATH` after the image's directories. A name the image already has is not exported. Two workspaces exporting the same name: the first installed keeps it; the other is reachable as `luma-ws <release> <command>`. `../share/man` and `../share/bash-completion` beside the shims make `man` and completions work. Inside a workspace, its own commands come first.
5. **Host commands from inside**: none. A workspace process cannot start a program on the host; that is what keeps it out of the person's keyring and applications' data. The person's own terminal runs on the host and reaches both.
6. **Development applications** (section 2 rule 3) install into the workspace of their family and run in it, so an editor's terminal, debugger and build see the compiler and headers installed with the same family's command. Flatpak IDEs keep their SDK extensions; reaching a workspace from a Flatpak sandbox is not part of this step.
7. **The Fedora workspace** follows the image's Fedora release, so a program built in it runs on the image. Programs built in other workspaces run on the image only where their C library is not newer than the image's.
8. **Homebrew** stays in its prefix (`/home/linuxbrew/.linuxbrew`, which resolves under `/var/home` on Luma) and runs against the host as it does on every distribution; Luma records the prefix as a workspace, lists it, and removes it in one step. It is not sandboxed beyond the person's own rights. **Nix**: the image provides an empty `/nix` mount point and a `nix.mount` from `/var/lib/nix`, enabled by the first install; a single-user Nix is a workspace, the multi-user daemon is a system module (section 5).
9. **pip, npm, cargo, go** write where they always do (`~/.local`, the workspace's or the person's npm prefix, `~/.cargo`, `~/go`). Their manifests (`*.dist-info`, `lib/node_modules/*/package.json`, `~/.cargo/.crates2.json`, `~/go/bin`) are read to list them under the workspace or home they belong to; Remove runs the tool's own uninstall. `sudo pip install` meets the distribution's externally-managed marker, as on Debian 12+ and Fedora.

### 4. Install scripts

Luma does not change `sh`, `bash` or `sudo`, and does not intercept pipes. What happens follows from what the script does:

1. **Scripts that call a package manager** (`get.docker.com`, NodeSource, Tailscale's `install.sh`, most vendor scripts) reach the dispatcher through `apt`/`dnf`, are classified like a typed command, and write their sources into `/etc/apt` or `/etc/yum.repos.d`, which the dispatcher reads. These work when the script accepts Luma's identity or reads a codename it can find (section 2, open decision 2); a script that refuses unknown distributions prints its own refusal, as on any other unlisted distribution.
2. **Scripts that copy files** into `/opt`, `/usr/local`, `/etc/systemd/system` or add system users keep working as today: those paths are writable (ADR-038). A root service (`luma-install-watch`, fanotify on those trees with `FAN_REPORT_DFID_NAME`, the same privilege model as `luma-refusal-watch`) groups what appears within one process group and session into one "installed by a script" entry: the command line (`curl … | sh` is read from the process group's `curl`/`wget`), the files, units and users it created. The entry is listed with its origin and has a one-step Remove (stop and disable units, delete exactly those files, remove the users it created). Attribution is best effort; anything it cannot attribute is listed by path.
3. **Making it an application.** When an entry is self-contained (a payload in `/opt/<name>` or binaries in `/usr/local/bin` with no unit), the list offers to move it into the store as an archive application on the newest userland that satisfies its libraries (the step 2 archive path). The original stays until the application has started from the store once.
4. **Scripts with a unit** (Ollama: a binary in `/usr/local/bin`, a user, `ollama.service`) are offered as a portable service (section 5) with the privileges the unit declares.
5. **Home-only installers** (`rustup`, `nvm`, `pyenv`, `bun`) write only in the home. They are listed through their manifests (section 3) and change nothing else.
6. **`.run` files and makeself archives opened in Files** go to Valet, which extracts them with the archive's own `--noexec --target` and classifies the result: a payload with a launcher is an archive application; one that builds kernel modules (NVIDIA's `.run`, VMware) is refused with the plain reason and, for NVIDIA, Luma's signed module named; anything else is run in a capture sandbox (a fresh copy of the default workspace's release with a writable root) and what it changed becomes a workspace change or an archive application.

Limits, stated: a script run from a terminal runs on the host with the person's rights, before Luma sees anything. Capture is after the fact for those, and a script that deletes or edits existing files is only recorded, not undone. Scripts that patch `/usr` fail on Luma as they do today.

### 5. System modules (step 5)

Anything that must change the system is a system module: listed apart, with what it may do, removable in one step. It lives outside the home: `/var/lib/luma/system-modules/<id>/` (record and state) and either an image layer or a portable service image.

1. **Kernel modules.** Luma builds the out-of-tree modules on its signed list (NVIDIA's open and proprietary modules, `v4l2loopback`, `xone`, VirtualBox's, others by request) for every kernel it ships, in the image build, against that kernel's exact headers, signed with Luma's module key, as kmod packages pinned with the kernel in Luma's pool (ADR-038's recommendation). `dnf install akmod-nvidia`, `apt install nvidia-driver` or `v4l2loopback-dkms` map through a signed name list to that build: one `Luma:` line says Luma's build of the same module is added instead of building on the device, and asks when interactive; with `-y` it proceeds, because the module is what was asked for. The kmod is layered with rpm-ostree; the NVIDIA userspace that matches the module comes with it (the graphics route `nvidia`, step 2). On Secure Boot machines Luma's key is enrolled once through MOK, which needs a restart and the person at the firmware screen. The update graph holds a device on its current release until every module it has layered is built for the new kernel (the per-device holds the signed ARM graph already has, extended to the x86_64 graph). A module not on the list is refused: the tool's failure code and one line saying Luma does not load modules built on the device, why (they break at the next kernel and cannot be signed), and where to ask for it. aarch64: modules are built only for Luma's own kernel streams (one Luma kernel), not for vendor device kernels.
2. **Services.** A root service, from a package or a script, runs as a portable service: its package's tree from the store, built on its own userland exactly as an application's, checked out to `/var/lib/portables/<name>` (root-owned) and attached with `portablectl attach` and the package's unit names as prefixes. Its privileges come from its unit, mapped onto a Luma profile (none; network; network and `/dev/net/tun` with `CAP_NET_ADMIN` for VPNs; trusted). The profile is shown at install and in the list in plain words; "trusted" is shown as full control of this computer (container engines such as `docker-ce`, the Nix daemon). Its command-line client is exported with the service's socket reachable. Services that need NSS or PAM modules, or that edit `/etc` files other than through D-Bus APIs (`systemd-resolved`, NetworkManager), are refused with the reason, or installed with the parts that will not work named.
3. **Printers.** A printer driver package (CUPS filters, backends, PPDs) becomes a Printer Application: its files and OpenPrinting's `legacy-printer-app` (pappl-retrofit) built on the driver's userland, run as a portable service with network and USB printer access. CUPS on the image finds it over IPP like a network printer. Scanner backends (SANE) have no production-ready equivalent: scanners that speak eSCL or WSD work without a driver; vendor SANE backends are refused with the reason in this step.
4. **`dnf install` changes the image only for these.** Kernel modules and the packages the dispatcher classifies as system modules that are not services (login shells, PAM/NSS modules from Fedora, firmware) are layered as today. Everything else goes to the store or a workspace. Packages already layered today stay layered; the list offers to move each one (applications to the store, command-line packages to the Fedora workspace) and only moves it on the person's word, keeping the layer until the new copy has run once.
5. **Removal in one step.** Remove on a system module undoes the whole module: `portablectl detach --now` and delete its image and, by choice, its state; or `rpm-ostree uninstall` of the layer, applied live where rpm-ostree can and otherwise at the next restart, said first. A module that an application depends on (a VPN's service) is removed with it.

### 6. Permissions: one list for every class

Every class appears in the one list with the step 3 surface (#534 engine, #537 pages): origin, size, what it may reach, what it has used, updates, Remove. What each class shows:

| Class | File access | Devices | Network | Background | Other |
| --- | --- | --- | --- | --- | --- |
| Application (store, capsule, AppImage, Flatpak) | level (chooser / named folders / all) | portal grants and device requests | on/off | sign-in, background | as step 3 |
| Snap | snapd's interfaces, read-only | snapd's | snapd's | snapd's | "confinement is limited on Luma" |
| Workspace | home, fixed (never-list excluded) | as the person | on/off | user services it runs | packages, sources, exported commands, pip/npm/cargo/go lists, rollback |
| Script entry | not sandboxed | — | — | its units | files, units and users it created; "make it an application" |
| System module | its profile in words | its device list | per profile | always (a service) | signer (kernel modules), service status, restart needed |

The engine side is the same store: workspace and system-module rows go in the `luma` table under their identity (`org.projectluma.Workspace.<release>`, `org.projectluma.SystemModule.<id>`).

New UI, as design requests for the Website session (no visuals decided here):

1. Workspace page in Settings → Apps: packages, sources, exported commands, language-tool lists, rollback, Remove.
2. System module page: privileges in plain words, the kernel-module signer and Secure Boot state, service status, restart-needed state; the install sheet for a module (also shown when a command asks in a terminal: the terminal text is the source, the sheet mirrors it).
3. "Installed by a script" entry and its "make it an application" offer.
4. The Files "Applications" location and the folder view of one application (tree, data, size own/shared).
5. Kept-data entries.
6. The quiet notice after a command-line install (suggested level applied, review pending; never blocks the command).
7. The split entry for an application with its service (one row, two parts).
8. Phone layout of all of the above (drawer check).

### 7. Order of work and gates

Each sub-step is its own branch, merged in order. Each has the fallback named; a sub-step that fails its gate does not ship and the previous behaviour stays.

| Sub-step | What | Fallback |
| --- | --- | --- |
| 4.0 | Application folder, `.exports` farm, migration of every record kind (store, capsule, AppImage, archive) | Old paths kept and read until the move succeeds per application |
| 4.1 | Queries: `dpkg`, `dpkg-query`, `rpm -q`, `apt list/policy/show`, `dnf list --installed` across image, workspaces and applications. Read-only | Image-only answers, as today |
| 4.2 | Workspaces (Debian/Ubuntu, Fedora): build, run, exports, keyring broker, snapshots; reachable only through `luma-ws` | — (new, nothing replaced) |
| 4.3 | `apt`, `apt-get`, `dpkg -i`, `add-apt-repository`, hand-written sources, `/usr/share/keyrings`; Valet uses the classifier | Today's translation to Fedora names, announced, when the release cannot be reached or the classifier cannot place the request |
| 4.4 | `dnf`, `yum`, `rpm -i` classify: applications to the store, command-line packages to the Fedora workspace, system modules layered | Today's live layering |
| 4.5 | `pacman`, `zypper` with the Arch snapshot and openSUSE userlands | One line and the tool's failure code |
| 4.6 | Flatpak and snap listing, Homebrew/Nix registration, language-tool lists, install watch, `.run` in Valet | Today's behaviour without the listing |
| 5.1 | Signed kernel modules, update holds, refusal path | No kmods (today: `akmod-*` fails at the next kernel) |
| 5.2 | Portable services and profiles; split application + service | Layered as today, labelled |
| 5.3 | Printer Applications | Layered CUPS driver as today |
| 5.4 | Moving today's layered packages on request; one-step removal for modules | Layer stays |

**Gate for every sub-step**: on x86_64 and aarch64 (the aarch64 VM matrix being built now, plus one ARM device for 5.1), SELinux enforcing, from a clean install of the candidate nightly: install, start or run, update, roll back, remove, with the zero-leftover listing; the ADR-038 gates (`no-install-hurdles.sh`, `tests/os/no-install-hurdles/matrix.sh`) rewritten to expect the real tools' output and the new placement, and still passing every check that does not change by design; the installer unit suite; `depot-opens`. Kernel modules and graphics also on Intel, AMD and NVIDIA hardware (the GPU test plan). The corpus:

- Applications: Chrome, VS Code (`.deb`, `.rpm`), Discord, Slack, Zoom, Mousepad (`.deb`, `.rpm`, `apt install mousepad`, `dnf install mousepad`), FeatherPad, Obsidian AppImage, zsnes (i386).
- Command line: `htop`, `ripgrep`, `build-essential`, `libssl-dev`, `python3-venv`, `nodejs` from NodeSource, `gh` from its vendor repository, `@development-tools`.
- Development application: VS Code compiling a C program against `libssl-dev` from the same workspace.
- Services: `tailscale`, `docker-ce`, `syncthing` (user service).
- Kernel modules: `v4l2loopback-dkms`, `akmod-nvidia` (hardware), one module not on the list (refusal).
- Printers: `printer-driver-gutenprint`, one vendor driver `.deb`.
- Scripts: `get.docker.com`, Ollama's `install.sh`, `rustup`, Homebrew, the Nix installer, one makeself game installer.
- Scripted: a Dockerfile-style `apt-get update && apt-get install -y …` without a terminal; `dpkg -s` checks before install; exit codes on failure.
- On aarch64, every item whose vendor ships aarch64; x86_64-only packages fail with the same message they give today (FEX is step 6).

**Measured before 4.2 ships** (no numbers exist yet): committing a workspace root after a 20-package transaction on NVMe (target: under 5 s added; otherwise snapshots only before upgrades and removals); first `apt install htop` on a device with no workspace (download, disk, seconds); a `dpkg -s` across ten applications and two workspaces (target: under 200 ms); shim start cost on a workspace command (target: under 50 ms over the bare program).

**Risks.**

- Workspace snapshot cost is unmeasured and grows with the root.
- Many vendor scripts read `ID` and codenames from `os-release`; without open decision 2 many fail on Luma, as they mostly do today.
- Kernel modules couple the update cadence to NVIDIA's support for new kernels; a held device misses security fixes until the module builds. The hold is shown on the device with its reason.
- The per-person store can be corrupted by the person's own tools changing file modes; verify catches it, re-pull fixes it.
- Ubuntu's `universe` (most command-line and desktop packages) has no guaranteed security updates without Ubuntu Pro.
- Every class adds code on a path people use daily; the passthrough variables and per-request fallbacks are the escape hatch, and every fallback is logged for Vitals so it is counted, not hidden.

**Open decisions for the owner.**

1. **Default release for a bare `apt install NAME`.** Recommendation: the newest Ubuntu LTS in standard support. Most `apt` instructions people follow are written for Ubuntu; PPAs and `add-apt-repository` only work there; vendor repositories support both. Against it: `universe` has no guaranteed security support, where Debian stable covers all of `main` for three years plus LTS. The list shows "community-maintained" on packages from `universe`, and the default can be switched to Debian stable per device (`luma-ws default apt debian-13`). Package files keep choosing their userland from their dependencies either way.
2. **Codenames in `/etc/os-release`.** Add `UBUNTU_CODENAME=<default apt release>` (as Linux Mint does) so vendor scripts that read it build working source lines, while `ID=luma` and `ID_LIKE=fedora` stay true. Recommendation: add it; it says which release `apt` installs from, which is true. Changing `ID` or `ID_LIKE` is not proposed.
3. **Kernel modules on the signed list at launch.** Recommendation: NVIDIA (open and proprietary), `v4l2loopback`, `xone`; the rest by request.
4. **Store location.** Recommendation: per person for applications and workspaces (as shipped), system-wide only for system modules; revisit if Luma allows more than one person per device.
