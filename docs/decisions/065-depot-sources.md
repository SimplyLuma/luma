# ADR-065: Depot Sources

- **Status:** Proposed
- **Date:** 2026-12-16
- **Owner:** Project Luma
- **Review basis:** `src/luma-depot`, `src/luma-installer/luma_installer` (`depot_flatpak.py`, `depot_catalogue_v1.py`, `depot_channels.py`, `depot_deb_repository.py`), `src/luma-install-commands`, `tools/depot-review`, `image/luma-desktop/scripts/configure-system.sh`, ADR-052 with its amendments, ADR-064; AppStream and DEP-11 as published by Flathub and the distributions
- **Extends:** ADR-052 (one application model), which extends ADR-050 (universal packages). ADR-050's text is not on `main`; this ADR relies on it only as carried by ADR-052.
- **Revisit trigger:** ADR-052 step 2 (the store and per-application userlands) slipping or changing shape; Flathub changing how it signs or publishes metadata; a second person per device

## Context

Luma offers other desktop environments as Mods without letting them break the base (ADR-064). People want the same for applications: everything Linux has, from Depot, without giving up the default of apps Luma has reviewed. This ADR decides how Depot reaches outside sources (Flathub, other distributions' repositories, sources a person adds), how their apps are shown, and how that stays safe.

### Depot today

**Formats.** Depot installs from a small, fixed set of channels:

| Channel | How | Updates |
| --- | --- | --- |
| Luma Flatpak remote (`luma`) | Luma's apps and developer apps that passed review. The remote is added from the shipped `luma.flatpakrepo` with its own key (`depot_flatpak.py`). | Six-hourly in the background (`luma-depot-app-updates.timer`, `luma_depot/autoupdate.py`); an update that asks for more waits. |
| Flathub | Only app ids the signed catalogue lists. `depot_flatpak.py` compiles in two remotes, Flathub and `luma`, and never adds or edits any other. | Same six-hourly path. |
| Snap | Strictly confined snaps from a publisher the Snap Store has verified, pinned in the catalogue (`depot_channels.py`). | snapd. |
| Publisher RPM repository, Fedora package | Key pinned by fingerprint; package layered into the system image with rpm-ostree (`depot_channels.py`, ADR-038). | With Luma's system updates. |
| Publisher APT repository | Signed `InRelease` checked against a pinned key; the `.deb` runs in a Debian capsule (`depot_deb_repository.py`). | When the person chooses Update. |

Mods (ADR-064) and firmware (LVFS stable only) are separate pages.

**Flathub on the system.** `luma-install-commands` ships Flathub as an unfiltered, static system remote (`/usr/share/flatpak/remotes.d/flathub.flatpakrepo`), and `configure-system.sh` fails the image build if it is missing or filtered. So `flatpak install flathub …` works today. Depot lists only the Flathub apps the catalogue names. Flathub's AppStream is downloaded by `luma-depot-appstream.service` and its timer; until it lands, listings draw a monogram (`luma_depot/native_metadata.py`). Opening a `.flatpakrepo` file already adds a per-user remote through the installer (`luma_installer/backends.py`), with no listing in Depot.

**Catalogue.** The Hub is the single source of listings. The review pipeline signs it with the minisign key `depot-catalogue-v1` and publishes it at `dl.simplyluma.com/depot/catalogue/v1/catalogue.json`. The device verifies it against `src/luma-installer/data/depot-catalogue-v1.pub`, refuses a copy older than the one it kept, and refuses third-party ids that would take a Luma app's place (`depot_catalogue_v1.py`). Listing data is display and routing only; libflatpak proves the ref and its signature.

**Review.** `tools/depot-review` checks every submission: integrity, identity and reserved ids, runtime, architecture (x86_64 required), ClamAV, permissions in Depot's eleven words, metadata minimums (summary length, 512 px icon, screenshot sizes), and an install-launch-uninstall run in a throwaway Luma VM. It publishes to the `luma` remote and signs the catalogue.

**How trust is shown.** `luma_depot/channels.py` writes the source line: "From Luma" (verified by Luma), "From Flathub · Verified" or "· Community package", "From \<publisher\>", plus an update note per channel. Each listing carries a tier, `luma`, `verified` or `listed` (`luma_depot/providers.py`). Under ADR-052 a Flatpak that asks for more than the narrow grants in `data/flatpak-narrow-grants.json` is shown as **full control**. Ratings and reviews come from Luma's own service. Reading is anonymous; writing needs a Luma Connect enrolment (`luma_depot/reviews.py`).

**Base system.** The OS is an OSTree image with exactly one OSTree remote, `luma`. `configure-system.sh` fails on any other.

## Decision

1. **A source is a place apps come from, not a way they run.** Every app from every source runs under ADR-052: a Flatpak stays a Flatpak, and a distribution package becomes an application tree on its own userland. No source ever writes to the system image, adds an OSTree or rpm-ostree remote, or installs a system module.
2. **Luma is always on and is the default.** With no other source turned on, Depot is what it is today. Other sources are off until the person turns them on, one by one.
3. **Built-in sources** are Flathub and the distributions ADR-052 supports as userlands. Each is a signed definition in the image. **Your sources** are the ones a person adds, validated as described under Trust.
4. **One listing per app.** When several sources carry the same app, Depot shows one page with the source to install from, Luma first, and the others under "Also from".
5. **AppStream is the metadata.** Each source's own AppStream catalogue fills the listing. Luma's catalogue can correct it, block it or mark it, but never needs to for an app to appear.
6. **Trust is shown, never implied.** Each app page and search result says which source it comes from and who checked it.

## Options for outside distribution repositories

| | Flathub as a built-in source | Per-distribution containers (Distrobox or toolbox style) | Foreign repositories on the host | ADR-052 application trees |
| --- | --- | --- | --- | --- |
| Breaks the base | No | No | **Yes** | No |
| Per-app permissions | Flatpak sandbox, mapped by ADR-052 | None: one shared container with the whole home | None: full root trust | ADR-052 permissions |
| Updates | Flathub publishes; Depot applies | By hand inside each container | Tied to OS updates; can block them | Re-resolved, test-launched, rolled back |
| Removal | Exact | Leaves the container's state | No clean removal | Exact, with a zero-leftover check |
| Cost | Shared runtimes | One full userland per distribution | Small | 530–610 MB on disk for the first app per release (ADR-052) |
| Exists today | Yes (remote configured, Depot lists a curated set) | No | Partly, for Fedora-compatible RPMs (ADR-038) | Planned, ADR-052 step 2 |

**Flathub as a built-in source.** This is the cheapest and largest win. The remote, the AppStream download and the install path already exist. Only the admission list (`depot_flatpak.py`'s catalogue gate) keeps Depot from listing all of Flathub.

**Per-distribution containers.** Distrobox-style containers do run another distribution's packages, and they export launchers to the app grid. But all of a distribution's apps share one mutable userland. Updating one can break another, and none of them has its own permissions: each sees the whole home and the session bus. Nothing re-tests an app after an update. ADR-052 already rejected one container per app and keeps containers like these as workspaces, for command-line and development tools only (ADR-052 §3). As a store backend they would make outside apps second-class.

**Foreign repositories on the host.** This breaks the base system, and the reasons are structural:

- *Libraries and ABI.* A Debian, Ubuntu or Arch package is built against that distribution's glibc, libstdc++, OpenSSL, ICU and toolkit versions and sonames. Its dependency names do not exist on Fedora. Satisfying them on the host means installing a second copy of core libraries over Luma's, or translating names and hoping the ABI matches. Luma's `apt` translation shows how that ends: it works for some packages, and only for one distribution.
- *Two package managers, one `/usr`.* dpkg and rpm each believe they own `/usr`. A foreign repository can also ship a newer glibc, systemd or Mesa than the base, and the package manager takes it, because the newest version wins.
- *rpm-ostree and bootc.* `/usr` is a read-only image. Every host install becomes a layered deployment that has to be re-resolved on every OS update. When a layered package conflicts with a new base, the OS update fails, so one outside repository can hold back Luma's security updates. The image can't be reproduced, and rollback rolls the outside packages back with the OS.
- *Root and removal.* Maintainer scripts run as root on the host. Removing a package does not undo what its scripts did.

ADR-052 already rules this out ("Install into the host"). Today's `repo-install` path, which layers publisher RPMs, is the one exception still shipping. This ADR stops it from growing: no outside source uses it, and its listings move to application trees when ADR-052 sub-step 4.3 lands.

**ADR-050 and ADR-052.** ADR-050 set the goal that any `.deb` or `.rpm` runs as a first-class app. ADR-052 is the mechanism: one read-only tree per app, built by the distribution's own package manager from its signed repositories, a shared OSTree store, a bubblewrap launcher, device graphics, and scheduled re-resolution with a hidden test launch and rollback. A distribution source in Depot is a front end to that, and nothing more. Depot lists the distribution's applications, and ADR-052 builds and runs whichever one the person picks. The difficult work, the userland, the sandbox and the updates, is already decided there.

### Recommendation

- Flathub becomes a built-in source first, on the existing remote.
- Distribution sources come only as ADR-052 application trees, each distribution as ADR-052 supports it as a userland.
- No foreign repository is ever added to the host.
- Distrobox-style containers stay workspaces for tools, outside Depot.

## Metadata

**Where it comes from.** Every source publishes AppStream. Depot reads it the way it already reads the placeholder catalogue (`luma_depot/appstream_catalogue.py`, through libappstream with an XML fallback):

- Flathub: the remote's `appstream` branch per CPU. libflatpak already downloads it (`native_metadata.py`). Icons are in the branch; screenshots are URLs on Flathub's media host.
- Debian and Ubuntu: DEP-11 YAML per suite, component and CPU, with icon tarballs, in the repository itself.
- Fedora, Arch, openSUSE and EL: each distribution's AppStream data. Phase 3 confirms the exact delivery for each before it is wired in, as a check, not an assumption.
- Your sources: the AppStream the source publishes. A Flatpak repository has it. An APT or RPM repository may or may not.

**Mapping into Depot's model** (`providers.App`):

| AppStream | Depot |
| --- | --- |
| component `id`, `launchable` | `app_id`, `flatpak_id`; duplicate matching across sources |
| `name`, `summary`, `description` | `name`, `summary`, `description` |
| `developer`/`developer_name` | `developer`; `developer_verified` only from Flathub's verification or Luma's catalogue |
| `icon` (cached, then remote) | `icon_name` / `icon_url` |
| `screenshots` (with `environment`, default first) | `screenshots`, desktop or phone by size and environment |
| `releases` | `releases`, release notes |
| `categories` | Depot categories, through a fixed table |
| `content_rating` (OARS) | `age_rating` |
| `project_license` | `licence` |
| `url` homepage, help, vcs-browser | `homepage`, `support_url`, `source_url` |
| `requires`/`recommends`/`supports` for display, control and internet | phone, tablet and TV filtering; the TV input labels in `tv_facts.py` |
| Flatpak `finish-args` / package classification | `permissions` in the eleven words, with the full-control rule |

The listing's `tier` gains a fourth value, `source`, for an app shown only because a source is on.

**Overlay, not copy.** Luma does not import whole outside catalogues into the Hub. Each device reads each source's AppStream directly, and the Hub publishes a small signed **source overlay** inside catalogue v1. The overlay holds blocked ids with a reason, verified-publisher marks, merges of duplicate ids, corrected art or text, and Luma's own picks (today's curated Flathub listings). The Hub stays the single source for anything Luma says about an app.

**When metadata is missing:**

- No icon: the existing monogram.
- No screenshots: the page goes without a gallery. It never shows a stock image.
- No AppStream entry at all for a package that has a launcher: the app is listed from its `.desktop` file and package description, marked "Basic listing", and kept out of Today and the browse shelves. It is still found by search.
- No launcher: the package is not an app and is not listed. ADR-052 sends it to a workspace.
- Classified as a system module: not listed from an outside source.

**Reviews.** Luma's reviews service keys by catalogue slug. It extends to outside apps keyed by AppStream id, so a review follows the app across sources, with the source shown on each review. Reading stays anonymous, and writing still needs Luma Connect.

## Trust

**Three marks, on every result and app page:**

| Mark | Meaning | Lucide icon |
| --- | --- | --- |
| **From Luma** | Built or reviewed by Luma's pipeline and signed by Luma | `badge-check` |
| **Picked by Luma · from Flathub** (or another source) | Luma listed it and checked the listing; the source built it | `bookmark-check` |
| **From Flathub**, **From Debian 13**, **From Ubuntu 24.04**, **From \<your source\>** | Shown because that source is on. Luma did not check it. | `package` (built-in), `link` (yours) |

Flathub's own "Verified" mark keeps its wording, "From Flathub · Verified". A Flathub app's page says what Flathub's verification means: the publisher, not the code.

**Turning a source on.** The source's row grows in place into the confirmation, following the action-bar rule: no modal dialog. It says four things, then offers **Turn on** and **Not now**:

1. who builds and checks these apps (for example, "Flathub's community and publishers build these apps. Luma hasn't checked them.");
2. what can't happen ("They can't change Luma or reach your keys, passwords or other apps' data.");
3. who updates them;
4. what it costs ("The first app from Ubuntu 24.04 downloads about 165 MB of shared files").

It appears once per source. A source on one device is offered, not turned on, on the person's other devices.

**Permissions and sandboxing per source.** These are ADR-052's rules, unchanged:

- Flathub and Flatpak sources: the Flatpak sandbox, with ADR-052's mapping and the full-control label. Protected paths stay excluded.
- Distribution sources: an ADR-052 tree, with the bubblewrap launcher, per-app SELinux category and portals. Desktop apps get all files (Amendment 3) and never keys, sessions or other apps' data.
- No source can install a system module, a kernel module, a service or a Mod. These stay Luma-signed (ADR-052 §4, ADR-064).
- A package that asks for device rules or root shows that request on the install sheet, as ADR-052 §2.5 says.

**Updates: who updates what.**

| What | Built by | Delivered by | When |
| --- | --- | --- | --- |
| Luma OS (image) | Luma | Luma, OSTree remote `luma` only | OS updates. No source can touch them. |
| Luma apps | Luma or developers through review | Depot | Six-hourly background update |
| Flathub apps | Flathub publishers | Depot through libflatpak | The same six-hourly path; an update that asks for more waits, as today |
| Distribution apps | The distribution | Luma rebuilds the tree (ADR-052 §1.7) | On a schedule: re-resolve, hidden test launch, swap between runs, keep the previous tree for rollback. Marked when the release leaves security support. |
| Your sources | The source | As for its kind | As above. If the source's key or address changes, updates hold and the app page says why. |

**Adding your own source.** "Add source" takes a link or a file: a `.flatpakrepo`, a deb822 `.sources` or one-line APT entry, or a `.repo` file. Depot then:

- requires HTTPS for the repository and the key;
- requires a signing key, downloads it, shows its fingerprint and the publisher's name for the person to confirm, and pins it. A later key change holds updates; it is never accepted silently.
- fetches the repository's signed index before saving, to prove the key signs it;
- names the userland, for APT and RPM sources the distribution release the source is for, and refuses a release ADR-052 doesn't support;
- stores the definition and key with the person's other third-party keys (`/var/lib/luma/keyrings`, ADR-052 Amendment 1), never in the image.

These **can't be added**:

- an unsigned repository; `[trusted=yes]`, a source without `signed-by`, or a key in `trusted.gpg.d` (already refused by ADR-052);
- plain HTTP;
- an OSTree, rpm-ostree or bootc remote, or anything that would update the OS;
- a source that claims Luma's reserved id prefixes; those ids are dropped from its listing;
- install scripts. They go through `luma-install` (ADR-052 §5.3), not Sources;
- a Snap Store, another store front end, or a Mod source.

A source on the local network is allowed with a key and is labelled "On your network".

**Turning off and removing.** These are two actions:

- **Turn off** stops browsing the source. Its apps stay installed and keep getting updates, and the Library lists them under the source.
- **Remove source** first lists the apps installed from it, then removes them (data kept unless the person chooses otherwise, as ADR-052 removal does), the definition, the pinned key and the cached metadata. ADR-052's zero-leftover check proves it.

Built-in sources can be turned off but not removed. The Flathub remote also serves `flatpak` commands, so it stays in the image.

## Interface

Depot keeps its places (`luma_depot/shell.py`): Today · Browse: Apps, Looks, Tweaks · Yours: Library, Updates, Mods. Sources adds none. It lives at the sidebar foot, as a filter drawer, following the LumaUI rule. The drawer lists which sources Depot is showing, with a check per source and a **Manage sources** row. The Sources page has a one-subject bar: its title and one action, **Add source**. Icons are Lucide only.

**Desktop, Sources page:**

```
┌────────────────┬──────────────────────────────────────────────────────┐
│ Today          │ Sources                                   [+ Add source]│
│ BROWSE         ├──────────────────────────────────────────────────────┤
│ Apps           │ ✓ Luma                                    Always on   │
│ Looks          │   Reviewed and signed by Luma                         │
│ Tweaks         │                                                       │
│ YOURS          │ ▣ Flathub                                    [ ○ ]    │
│ Library        │   Thousands of apps from their publishers. Not        │
│ Updates        │   checked by Luma.                                    │
│ Mods           │                                                       │
│                │ ▣ Debian 13 · Ubuntu 24.04 · Fedora …        [ ○ ]    │
│                │   (one row each)                                      │
│ ────────────── │ YOURS                                                 │
│ Showing:       │ ◇ example.org apt          On · 3 apps     [ ● ]  ⋯  │
│ Luma, Flathub ▾│                                                       │
└────────────────┴──────────────────────────────────────────────────────┘
```

Turning a toggle on grows that row into the confirmation, with **Turn on** and **Not now** in the row. The ⋯ menu holds Turn off, Remove source and Show key. In these sketches ✓, ▣ and ◇ stand for the Lucide icons in the Trust table.

**App page:** the source mark sits under the name. When the app comes from more than one source, a source picker sits beside Install, showing Luma first.

```
  [icon]  Name
          Developer · ▣ From Flathub · Verified
          [ Install ▾ ]   Also from: Debian 13, Ubuntu 24.04
```

**Search** covers every source that is on, in one list, one row per app, each with its mark. When relevance is equal, Luma-checked results rank first. The filter drawer narrows by source. Results from sources that are off never appear, but a line at the end says "14 more in Flathub (off)" and opens that source's row.

**Tablet.** The same layout. The sidebar collapses to icons in portrait, and the filter drawer opens from the sidebar foot as a panel.

**Phone.** The places drawer opens from the bottom left, as today. The filter drawer is a section at its foot. The Sources page is full screen. The navigation button is top left, and the bar holds only **Add source**. A toggle's confirmation grows in place, so the page works as a drawer. The source picker on an app page opens as a bottom drawer.

```
┌──────────────────────────┐
│ ‹  Sources           [+] │
├──────────────────────────┤
│ ✓ Luma        Always on  │
│ ▣ Flathub          [ ○ ] │
│ ▣ Debian 13        [ ○ ] │
│ YOURS                    │
│ ◇ example.org     [ ● ] │
└──────────────────────────┘
```

Phones list only apps whose AppStream says they fit a phone (display length, touch), unless the person shows all. Apps listed this way are labelled.

**TV.** Sources is a row on the Library tab (the TV tabs in `tv_views.py` stay as they are). It is a focusable list with large toggles, and the confirmation grows in place, driven by the remote. Adding a source needs typing, so the TV says "Add sources on your phone or computer" and shows sources turned on there as offers. TV listings show only apps whose AppStream declares controls the TV supports, with the existing remote, controller and keyboard labels.

## Phased plan

Each phase ships alone and leaves Depot whole if the next never comes.

1. **Flathub source.** The Sources page with Luma and Flathub; the filter drawer; source marks and the `source` tier; search across Luma and Flathub; the in-place warning; Turn off. The admission gate in `depot_flatpak.py` opens to all of Flathub while Flathub is on. No new install or update path is needed. *Gate:* the existing Depot tests and `depot-opens`, plus install, update and remove of a sample of popular Flathub apps on x86_64 and aarch64.
2. **Overlay and reviews.** A signed source overlay in catalogue v1, edited in the Hub admin (blocks, picks, merges, corrections). One listing per app with "Also from". Reviews keyed by AppStream id. Phone and TV form-factor filtering for outside apps. The Hub schema changes first.
3. **Distribution sources.** Debian stable, Ubuntu LTS and Fedora, as ADR-052 application trees once ADR-052 step 2 and sub-steps 4.3–4.4 pass their gates. DEP-11 and Fedora metadata. The existing `repo-install` and Debian-capsule listings move to trees.
4. **More distributions.** Arch (dated snapshot, once ADR-052's `pacman` bootstrap exists), Linux Mint (on its Ubuntu base), openSUSE, EL. Each is data, not design.
5. **Your sources.** Add, validate, pin, Turn off, Remove, for Flatpak repositories first and then APT and RPM. The existing open-a-`.flatpakrepo` path in `backends.py` leads into the same flow, so a source added either way appears in Depot.

## Risks

- **Quality of outside apps reflects on Depot.** Mitigated by the marks, the overlay's block list and the per-source warning. Luma still gets the bug reports.
- **Flathub permissions.** ADR-052 measured that most popular Flathub apps ask for more than the narrow grants. Many outside apps will show full control. That is accurate, but it is a lot of red on the first screen.
- **Phase 3 depends on ADR-052 step 2.** If the store slips, distribution sources slip with it. There is no shortcut through the host.
- **Disk on phones.** Each distribution release costs hundreds of MB for its first app. The confirmation shows it, and ADR-052 collects unused files.
- **Privacy.** Browsing a source fetches its metadata and screenshots from that source's servers, and the warning says so. Routing media through `media.simplyluma.com` would avoid it, at a cost.
- **Metadata gaps.** Distribution AppStream coverage is uneven. "Basic listing" keeps those apps findable without letting them fill the shelves.

## Open questions

1. When Flathub is off, do today's curated Flathub listings stay, as "Picked by Luma · from Flathub"? Proposed: yes.
2. Do turned-on sources follow the person to their other devices as offers, or are they turned on there too, as small apps already are?
3. Phones and TVs: hide outside apps that don't declare they fit, with a "show all", or show everything with a label?
4. Reviews for outside apps: open Luma's reviews to them, with the moderation load that brings? Also bring in an outside ratings service read-only?
5. Proxy outside screenshots through Luma's media host for privacy, or fetch them from each source?
6. Is the Snap Store a source, or does snap stay limited to the verified, strictly confined listings it has today?
7. When does today's layered `repo-install` path stop taking new listings: now, or when ADR-052 sub-step 4.3 ships?

## Consequences

- Depot can offer nearly everything Linux has. Its default stays the reviewed set, and the system image stays Luma's alone.
- All outside apps follow ADR-052's permission, update and removal rules. Sources add listings and trust marks, not new ways to run apps.
- The Hub gains a source overlay and a fourth tier. Catalogue v1 grows a section, and devices without it behave as today.
