# Sync Counter

The smallest [Connect Sync](../../docs/developer/platform/connect-sync.md) app:
one zone (`counter`), one record (`count`) and a button. It shows the status
line and which device wrote the number ("from Living room TV, 21:04"), follows
other devices through the `changed` signal, and when two devices counted at
once lets the person keep one. Copy it and rename `com.example.SyncCounter` to
your own app ID, in the files and in their names: the icon is found by the app
ID.

It uses `LumaSync-1` from the `org.projectluma.Platform//44` runtime. Without
the Sync portal the library keeps the count in the app's own data folder and
the status line says "Saved on this device."

## Build and run

The runtime comes from the Luma remote. Luma has it already; on another
distribution add it first:

```sh
flatpak remote-add --if-not-exists luma https://dl.simplyluma.com/luma.flatpakrepo
```

```sh
flatpak install luma org.projectluma.Platform//44 org.projectluma.Sdk//44
flatpak-builder --user --install --force-clean build com.example.SyncCounter.yml
flatpak run com.example.SyncCounter
```

A local build like this is `unverified`: Sync keeps nothing for it and the
status line says so. Everything else works.

## Sign and install

Sync knows an app by the signature on the Flatpak commit it runs. Build into a
repository signed with your key, and install from it:

```sh
flatpak-builder --repo=repo --gpg-sign=KEYID --force-clean build com.example.SyncCounter.yml
flatpak build-update-repo --gpg-sign=KEYID repo
gpg --export KEYID > key.gpg
flatpak remote-add --user --gpg-import=key.gpg my-apps repo
flatpak install --user my-apps com.example.SyncCounter
```

Serve `repo` over HTTPS for other people and other devices.

## Register

1. Join the developer program and open
   [`simplyluma.com/connect/developer/sync`](https://simplyluma.com/connect/developer/sync).
2. Register the app ID, your remote's URL and its public key
   (`gpg --armor --export KEYID`, or the remote's `.flatpakrepo`), the label
   `counter` ("one number") and the expected size (a few bytes), and a contact.
3. Luma reviews it and installs your signed build to test it.
4. Once approved, install the signed build on two devices that are signed in
   to the same approved account and have Sync on (Settings › Connect).
5. Start it on both. An app installed from the command line gets one offer to
   sync: choose **Allow** on each device. Then count on both.

The `org.projectluma.sync` value in the metainfo lists the zone labels the app
uses, separated by spaces.
