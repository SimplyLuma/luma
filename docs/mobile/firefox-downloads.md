<!-- SPDX-License-Identifier: CC-BY-4.0 -->
<!-- Copyright 2026 Murat Angin -->

# Reach Firefox download actions on a narrow phone

If a download finishes but its folder button is missing, open **Downloads**
and choose **Show all downloads**. The Library window lists the downloaded
files. This route needs no profile changes.

Phoc can fit the Firefox window to the display while the download list
inside the popup still overflows. On a Titan 2 Elite running Firefox 158.0.1
on Wayland, the folder button began at x=502 in a 500 CSS pixel window.
The list has its own localized width, so resizing just the popup can still
leave the button clipped.

## Optional profile workaround

For a dedicated phone profile, narrow both the panel and the list. This is
a Firefox UI customization. It uses internal selectors that can change with
Firefox updates. It does not change web pages or require a system setting.

1. In the intended Firefox profile, open `about:support` and open its
   **Profile Directory**. Check for existing styles in `chrome/` first.
   The preference below enables custom styles throughout this profile.
2. In `about:config`, note the current value of
   `toolkit.legacyUserProfileCustomizations.stylesheets` and set it to
   `true`. Quit Firefox.
3. Create the profile's `chrome/` directory if needed. Append this block to
   `chrome/userChrome.css`, preserving any existing rules.

```css
@-moz-document url("chrome://browser/content/browser.xhtml") {
  @media (max-width: 600px) {
    #downloadsPanel-mainView {
      min-width: 0 !important;
      width: 78vw !important;
    }
    #downloadsPanel #downloadsListBox {
      min-width: 0 !important;
      width: 100% !important;
    }
  }
}
```

4. Reopen the same profile. Download a small file with a short name, then
   one with a long name. Open **Downloads**. Each row should show the
   folder button, and **Show all downloads** should remain reachable.

To undo, remove only this block, restore the preference to its previous
value and restart Firefox. The rule is scoped to browser windows up to
600 CSS pixels wide.
