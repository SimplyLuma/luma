# Repository instructions

Keep OS, bundled apps and the shared platform in one converged source tree. Device and architecture differences belong in profiles or scoped patches. Creative, Office and standalone Imager are separate products.

Preserve unrelated work, upstream notices and licenses. Never commit credentials, private evidence, user databases or generated images/packages. Run relevant component checks and report actual evidence; do not claim a test passed unless it ran successfully. Do not add a human sign-off on someone else's behalf.

Use README.md, BUILDING.md, CONTRIBUTING.md and SECURITY.md for public workflow guidance. Release publication and signing require their own authorized infrastructure; a source commit does not authorize deployment.

Keep user-facing changelogs brief and factual: name the concrete fix, addition or removal when known. Otherwise use “General bug fixes.” Never substitute mock-up text or claim improvements that were not verified for that release.

Devices and kernels: read docs/devices.md and docs/kernel.md first. A new device's pull request targets `devices/<codename>` here and its kernel work targets the SoC family branch in SimplyLuma/linux, never `main` or `luma-7.2`. Kernel commits each need the author's own `Signed-off-by`; ask the person to add it before anything is pushed. Commit source only, never built programs, `.ko` modules or archives. Kernel config lives in SimplyLuma/linux as a family fragment. Install under `/usr`, never `/usr/local`. Ship no carrier, country or personal settings (APNs, autoconnecting connections). Put modem storage or identity code (EFS/NV, `rmtfs` changes) in its own commit and explain in the pull request what it reads and writes. Rebase onto the target branch; no merge commits.

Never choose a package release in a change. Leave `Release:`, pins and the toolkit cohort pin at main's values; the release job assigns main's release plus one at merge (CONTRIBUTING.md, docs/decisions/056-release-at-merge.md).
