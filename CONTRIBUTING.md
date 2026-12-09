# Contributing to Luma

Changes to OS services, bundled apps, shared UI and hardware profiles belong in this repository. Separate Creative, Office and Imager products have their own scope.

Before opening an issue, search existing reports. Include the app or component, Luma build, CPU architecture, device, steps to reproduce, expected behavior and observed behavior. Remove personal data from logs and screenshots. A device profile is not a promise of hardware support.

For code changes, keep the scope focused, explain the resulting behavior, and run the relevant component tests. Include the commands and results in your pull request. UI changes should cover desktop and narrow layouts, keyboard and touch input, and light and dark appearance where applicable. Do not replace working integrations with cosmetic placeholders.

Preserve upstream notices and license terms. New original source follows the defaults in LICENSE.md; add an SPDX license identifier and the correct copyright attribution. Contributors must have the right to submit their changes. Do not add someone else's sign-off or claim tests you did not run.

Package releases are assigned when a change merges (docs/decisions/056-release-at-merge.md). Change the package's source and leave its `Release:`, its pins in `config/desktop/inputs.env` and `config/desktop/packages.txt`, and `config/os/desktop-toolkit-cohort.json` as they are on main. Write a new `%changelog` entry's release as `@RELEASE@` (`- 0.1.0-@RELEASE@`) and a floor on another package's new release as `@RELEASE:<package>@`. Set a release by hand only for a new package, a Version update, or a release shape the Source checks say cannot be counted.

Changes go through pull requests at https://github.com/SimplyLuma/luma. Fork the repository, push a branch and open a pull request against `main`. Checks run on Luma's own build server, not on GitHub Actions: for every pull request from a branch of this repository the branch is merged onto main, releases are assigned, the Source checks run, and every package whose source the change touches is built on x86_64 with its `%check` tests against the pinned builds of its Luma dependencies (tools/interim/merge-branch.sh --checks-only, with the jobs defined in ci/workflows), so a failing test blocks the merge. A pull request from a fork is built only after a maintainer has read its diff and adopted its commits, unchanged, into a `contrib/<author>/<branch>` branch of this repository. Merges also run on the build server: the change lands with a merge commit and its release commit, the packages it touches are built, and `main` moves there and is pushed here; GitHub's merge button is not used. gitlab.com/simplyluma/luma is a read-only mirror; its merge requests from 2026-11-26 to 2026-12-09 hold the review history of that period.

Never commit credentials, user databases, private device captures, VM disks, installer images, generated packages or caches. Build and release signing credentials stay outside the source tree. See SECURITY.md for reporting sensitive problems.

The main branch starts with one public baseline commit. Subsequent changes use ordinary reviewable commits and pull requests; source history is not rewritten to conceal later changes.
