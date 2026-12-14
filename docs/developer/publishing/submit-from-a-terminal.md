---
title: Submit from a terminal
summary: Submit new versions of your Depot apps with the luma-depot command, from your computer, CI or an agent. Signing in, what it can and can't do, the MCP server and the API behind it.
order: 6
section: Publishing
---

# Submit from a terminal

`luma-depot` sends a new version of an app you already have in Depot: the
builds, the words and the screenshots. You see exactly what goes out before
anything is submitted. Checks and review are the same as from
[Luma Connect](submitting-a-release.md).

The first version of a new app still starts in
[Luma Connect](https://simplyluma.com/connect/developer/new), and you need an
approved [developer program](developer-program.md) account.

## Get it

It is one file, for Linux and macOS, and needs Python 3.9 or newer.

```sh
mkdir -p ~/.local/bin
curl -fsSL -o ~/.local/bin/luma-depot https://simplyluma.com/developer/luma-depot
chmod +x ~/.local/bin/luma-depot
```

If your shell can't find it afterwards, add `~/.local/bin` to your `PATH`.

## Sign in

```sh
luma-depot login --name "Work laptop"
```

It shows a link and a code. Open the link in any browser, on this computer or
on your phone, enter the code, sign in to Luma Connect and approve. Never
approve a sign-in you didn't start yourself.

The sign-in is kept in the system keyring, or in a file only you can read when
there is no keyring. It ends after 60 days without use, when you change your
password, or when you disconnect it.

Every connected tool is listed in
[Luma Connect](https://simplyluma.com/connect/developer) with its name and when
it was last used. **Disconnect** ends it at once. You get an email each time a
tool is connected.

Add `--read-only` for a tool that may only list your apps and read reviews.

## Submit a version

```sh
luma-depot submit com.example.Notebook \
  --version 1.2.0 \
  --whats-new @whats-new.txt \
  --notes "Open it and write a note. No account needed." \
  --bundle notebook-x86_64.flatpak \
  --bundle notebook-aarch64.flatpak
```

`--whats-new` and `--notes` take text, or `@` and a file name. `--notes` is for
the reviewer and isn't shown in Depot.

The listing starts as a copy of what is live. Change it with:

- `--screenshot FILE`, once for each, replaces all screenshots. A file with
  the word `phone` in its name, like `phone-1.png`, or a 1170 × 2532 PNG, is a
  phone screenshot; the word `light` means light. Everything else is desktop and
  dark. `iphone-1.png` doesn't count: the word has to stand by itself.
- `--icon FILE` replaces the icon.
- `--listing FILE.json` changes any of `name`, `summary`, `category`,
  `website`, `support`, `license`, `description`, `runs`, `permissions` and
  `flags`:

  ```json
  {
    "summary": "Notes that stay on your devices",
    "category": "work",
    "runs": ["desktop", "phone"],
    "permissions": [{"word": "Camera", "reason": "To add a photo to a note"}],
    "flags": {"account": true, "data": true, "data_note": "Your email address"}
  }
  ```

  `category` is `create`, `work`, `media`, `play` or `tools`. `runs` takes
  `desktop`, `tablet`, `phone`, `tv` and `home`. `permissions` takes `Camera`,
  `Microphone`, `Location`, `Files`, `Internet`, `Notifications`, `Screen`,
  `Other apps`, `Passwords`, `Devices` and `System`. `flags` takes `mature`,
  `purchases`, `ads`, `account` and `data`, and replaces all of them.

Or put everything in one file and run `luma-depot submit --release release.json`.
File names are relative to it, and `@` files have to be in the same
folder and not hidden:

```json
{
  "app_id": "com.example.Notebook",
  "version": "1.2.0",
  "whats_new": "@whats-new.txt",
  "notes": "Open it and write a note. No account needed.",
  "bundles": ["notebook-x86_64.flatpak", "notebook-aarch64.flatpak"],
  "screenshots": ["desktop-dark.png", "phone-light.png"]
}
```

The command uploads to a draft, shows every build with its SHA-256 and every
word that changes, then asks. If you have an unsent version open in Luma
Connect, it continues that one. An interrupted upload picks up where it stopped
when you run the same command again.

When nobody is there to ask, it submits nothing and prints a code instead. This
submits exactly what was shown, and is refused if anything changed since:

```sh
luma-depot submit SUBMISSION_ID --code CODE
```

## See where it is

```sh
luma-depot apps
luma-depot status com.example.Notebook
```

`status` shows the same steps, checks and notes as Luma Connect. If review asks
for changes, run `submit` again with what's different.

## In CI

```sh
luma-depot login --name "Release CI" --ci-token depot-token
```

This writes a separate token to `depot-token`, good for 180 days. Put it in
your CI's secrets as `LUMA_DEPOT_TOKEN`, then delete the file. In the job:

```sh
luma-depot submit --release release.json --yes
```

`--yes` submits without asking, so run it only where a release is meant to go
out. It stops if the version holds something the command didn't give. Build
for every CPU first, then send all the bundles in one run: two runs at once for
the same app get in each other's way.

Anyone who has the token can submit versions of your apps for review until you
disconnect it.

## For agents

`luma-depot mcp` runs the same client as a
[Model Context Protocol](https://modelcontextprotocol.io) server over stdio:

```json
{"mcpServers": {"luma-depot": {"command": "luma-depot", "args": ["mcp"]}}}
```

Its tools are `depot_login`, `depot_apps`, `depot_status`, `depot_prepare`,
`depot_submit` and `depot_logout`. `depot_prepare` uploads and returns what
would go out, with a code; `depot_submit` needs that code. Keep your agent
asking you before `depot_submit`.

## What a connected tool can do

It can read your own apps and their submissions and, unless it is read-only,
send new versions of them for review. It can't apply to the developer program,
start or delete an app, withdraw a release, approve anything, read or change
your account, or reach anybody else's apps.

## The API

The command is a thin client of `https://hub.simplyluma.com/api/depot/v1`.
Answers are JSON. Errors are `{"error": "a plain sentence"}`, some with a `code`
a program can act on.

**Signing in.** `GET /api/depot/v1` names the `issuer`, the `client_id` and the
limits. Run the OAuth 2.0 device flow (RFC 8628, with PKCE) at that issuer, with
the scopes `depot:read` and `depot:submit`. Exchange the access token it gives,
once, for a tool's own tokens:

| | | |
| --- | --- | --- |
| `POST /tools` | `{name, kind: "computer" or "ci"}`, bearer: the issuer's token | `{access_token, expires_in, refresh_token, tool}` |
| `POST /token` | `{refresh_token}` | a new `access_token`, and a new `refresh_token` for a computer |
| `GET /tool`, `DELETE /tool` | | this tool; sign it out |

Access tokens last ten minutes; a request with an old one answers `401` with the
code `token_expired`. A computer's refresh token works once. If an old one turns
up again, the tool is disconnected.

**Versions.** Every request carries `Authorization: Bearer <access_token>`.

| | |
| --- | --- |
| `GET /apps`, `GET /apps/{app_id}` | your apps; one with its listing, releases and submissions |
| `POST /apps/{app_id}/versions` | `{type: "update" or "listing"}` → the unsent version, or a new one |
| `GET /submissions/{id}` | state, checks and the note from review |
| `PATCH /submissions/{id}` | `{version, reviewer_notes, listing}`, any of them |
| `POST /submissions/{id}/screenshots?form=desktop&theme=dark` | a PNG or WebP as the body; added to the listing |
| `POST /submissions/{id}/icon` | an SVG, PNG or WebP as the body |
| `POST /submissions/{id}/uploads` | `{arch, format: "flatpak", name, bytes, sha256}` → an upload with `received` |
| `PUT /uploads/{id}?offset={received}` | the next part, 16 MB at most |
| `GET /uploads/{id}`, `DELETE /uploads/{id}` | how much has arrived; give it up |
| `POST /uploads/{id}/finish` | checks the size and SHA-256, and makes it the build for that CPU |
| `DELETE /submissions/{id}/builds/{arch}` | removes a build from an unsent version |
| `GET /submissions/{id}/preview` | everything that would go out, what's missing, and a `code` |
| `POST /submissions/{id}/submit` | `{code}` |

A bundle can be 2 GB, a picture 20 MB. A picture gets an address as soon as it
is uploaded, before review. Nothing lists it, but anyone who has that address can
open it. Pictures are removed a week after nothing shows them any more. Too many requests answer `429`: wait a
minute. New fields can appear in answers; nothing is removed within `v1`.
