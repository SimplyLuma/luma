# SPDX-License-Identifier: Apache-2.0

"""Luma Connect contacts, over CardDAV.

Like the calendar, contact sync is a standard, not a Luma protocol: the source
of truth serves CardDAV (RFC 6352) and the device's own address book service
(Evolution Data Server) is its client, so every app that reads contacts from
EDS — Contacts, Phone, Messages — sees the same cards on every device, and an
edit anywhere is an edit everywhere.

What this adds is the setup nobody should do by hand: make sure the account
has a "Luma" address book, add it to this device and make it the one new
contacts go to, and once move the contacts that were only on this device into
it — after a backup, and only once the server confirms it holds every one.
"""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import time
from urllib.parse import unquote, urlsplit

from .connect_dav import DavError, credential, ensure_collection
from .connect_library import back_home, changed_here, contents, copied, keep_back, keep_here, moved, to_move
from .connect_sources import behind, left_over, unsent

COLLECTION = "contacts"
LOCAL_BOOK = "system-address-book"
MKCOL = ('<?xml version="1.0" encoding="utf-8"?>'
         '<d:mkcol xmlns:d="DAV:" xmlns:card="urn:ietf:params:xml:ns:carddav"><d:set><d:prop>'
         '<d:resourcetype><d:collection/><card:addressbook/></d:resourcetype>'
         '<d:displayname>Luma</d:displayname></d:prop></d:set></d:mkcol>').encode()


class ContactsSyncError(RuntimeError):
    pass


def _modules():
    import gi
    gi.require_version("EDataServer", "1.2")
    gi.require_version("EBook", "1.2")
    gi.require_version("EBookContacts", "1.2")
    gi.require_version("GLib", "2.0")
    from gi.repository import EBook, EBookContacts, EDataServer, GLib
    return EDataServer, EBook, EBookContacts, GLib


def source_uid(device_id: str) -> str:
    return "luma-connect-contacts-" + re.sub(r"[^a-z0-9]", "", device_id.lower())[:12]


def _client(registry, uid: str, book):
    source = registry.ref_source(uid)
    if source is None:
        raise ContactsSyncError(f"The address book {uid} is not available.")
    return book.BookClient.connect_sync(source, 30, None)


def _vcard(contacts, card) -> str:
    """A card as vCard text. EDS 3.60 writes the card in its own version;
    older bindings took the version as an argument."""
    try:
        text = card.to_string()
    except TypeError:
        text = card.to_string(getattr(contacts.VCardVersion, "30"))
    return _with_pictures(text)


_PICTURE = re.compile(r"^(PHOTO|LOGO)[;:][^\r\n]*?(file://[^\r\n]*)", re.MULTILINE | re.IGNORECASE)


def _with_pictures(text: str) -> str:
    """Evolution keeps a picture as a file of the address book the card is in, which goes with the book."""
    def inline(found):
        path = Path(unquote(urlsplit(found[2].replace("\\", "")).path))
        try:
            data = base64.b64encode(path.read_bytes()).decode()
        except OSError:
            return found[0]
        return f"{found[1].upper()};ENCODING=b;TYPE={path.suffix[1:].upper() or 'JPEG'}:{data}"
    unfolded = re.sub(r"\r?\n[ \t]", "", text)
    return _PICTURE.sub(inline, unfolded) if "file:" in unfolded else text


def _all_cards(client) -> list:
    _ok, cards = client.get_contacts_sync("(contains \"x-evolution-any-field\" \"\")", None)
    return list(cards or [])


def add_address_book(registry, data_server, glib, *, uid: str, url: str, username: str, password: str) -> None:
    source = data_server.Source.new_with_uid(uid, None)
    source.set_display_name("Luma")
    source.set_parent("carddav-stub")
    source.get_extension(data_server.SOURCE_EXTENSION_ADDRESS_BOOK).set_backend_name("carddav")
    webdav = source.get_extension(data_server.SOURCE_EXTENSION_WEBDAV_BACKEND)
    parsed = glib.Uri.parse(url, glib.UriFlags.NONE)
    webdav.set_uri(parsed)
    auth = source.get_extension(data_server.SOURCE_EXTENSION_AUTHENTICATION)
    auth.set_host(parsed.get_host() or "")
    auth.set_port(parsed.get_port() if parsed.get_port() > 0 else 443)
    auth.set_user(username)
    auth.set_method("plain/password")
    refresh = source.get_extension(data_server.SOURCE_EXTENSION_REFRESH)
    refresh.set_enabled(True)
    refresh.set_interval_minutes(15)
    source.get_extension(data_server.SOURCE_EXTENSION_OFFLINE).set_stay_synchronized(True)
    registry.commit_source_sync(source, None)
    registry.ref_source(uid).store_password_sync(password, True, None)


def sync_contacts(*, address: str, token: str, http, state: dict, scope: str,
                  environment: dict[str, str] | None, remote_changed: bool, data_directory: Path) -> str:
    if os.environ.get("PRAIRIE_EDS_MODE") == "disabled":
        return "contacts: address book service disabled, skipped"
    try:
        data_server, book, contacts_api, glib = _modules()
        registry = data_server.SourceRegistry.new_sync(None)
    except Exception as error:  # no EDS on this device
        return f"contacts: address book service unavailable ({error}), skipped"
    key = f"{scope}|contacts-dav"
    record = dict(state.get(key, {}))
    device_id = scope.rsplit("|", 1)[-1]
    uid = record.get("source_uid") or source_uid(device_id)
    status = "contacts: connected"
    if registry.ref_source(uid) is None or not record.get("url"):
        try:
            login = credential(address=address, token=token, device_id=device_id, http=http,
                               legacy_password=lambda: _legacy_calendar_password(registry, scope))
            url = ensure_collection(login["home"] + f"{COLLECTION}/", login["username"], login["password"], MKCOL, "MKCOL")
        except DavError as error:
            raise ContactsSyncError(str(error)) from None
        if registry.ref_source(uid) is None:
            add_address_book(registry, data_server, glib, uid=uid, url=url, username=login["username"],
                             password=login["password"])
        record.update({"source_uid": uid, "url": url, "username": login["username"]})
        default = registry.ref_default_address_book()
        if default is None or default.get_uid() == LOCAL_BOOK or left_over(default.get_uid(), uid):
            registry.set_default_address_book(registry.ref_source(uid))
        state[key] = record
        status = "contacts: Luma address book added"

    # Move what was only on this device, once, never without a backup, and
    # confirmed by UID as the calendar does: the server must hold every moved
    # card. A card the account already has (turning Contacts off copied the
    # account's cards into Personal; on again finds them there) is the
    # account's: it is not sent again unless Personal's copy is newer (REV),
    # so a stale copy never overwrites an edit made on another device.
    # What stays in Personal, and what is only sent once it is changed again: connect_library.keep_back.
    first = not record.get("migrated")
    if registry.ref_source(LOCAL_BOOK) is not None and (
            first or state.get(f"{scope}|dav-withheld", {}).get("contacts")):
        local = _client(registry, LOCAL_BOOK, book)
        from .connect_adopt import split_contacts
        from .connect_dav import stored_password
        split_contacts(state, scope, record, stored_password(device_id, address) or "", local, contacts_api,
                       contacts_api.BookOperationFlags.NONE)
        texts = {card.get_property("id"): _vcard(contacts_api, card) for card in _all_cards(local)}
        items = {card_uid: contents(text) for card_uid, text in texts.items()}
        moving = to_move(state, scope, "contacts", items, first)
        if moving:
            backups = data_directory / "contacts-backups"
            backups.mkdir(mode=0o700, parents=True, exist_ok=True)
            backup = backups / f"personal-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.vcf"
            backup.write_text("".join(text + "\r\n" for text in texts.values()), encoding="utf-8")
            os.chmod(backup, 0o600)
            from .connect_dav import stored_password
            password = stored_password(device_id, address) or ""
            username = record.get("username") or ""
            try:
                held = server_cards(record["url"], username, password)
            except DavError as error:
                raise ContactsSyncError(str(error)) from None
            stay, known = keep_back(state, scope, "contacts", {item: items[item] for item in moving}, held)
            texts = {card_uid: text for card_uid, text in texts.items() if card_uid in moving - stay}
            changed = changed_here(state, scope, "contacts", items)
            fresh = [card_uid for card_uid in texts if card_uid not in held]
            newer = [card_uid for card_uid in texts if card_uid in held and card_uid not in known
                     and (_newer(_rev(texts[card_uid]), held[card_uid]) or card_uid in changed)]
            texts.update({card_uid: _stamped(texts[card_uid]) for card_uid in newer if card_uid in changed})
            remote = _client(registry, uid, book)
            if fresh:
                ok, _uids = remote.add_contacts_sync(
                    [contacts_api.Contact.new_from_vcard_with_uid(texts[card_uid], card_uid) for card_uid in fresh],
                    contacts_api.BookOperationFlags.NONE, None)
                if not ok:
                    raise ContactsSyncError("The Luma address book did not accept the contacts; they stay in "
                                            f"Personal (backup: {backup}).")
            present = {card.get_property("id"): _vcard(contacts_api, card) for card in _all_cards(remote)} if newer else {}
            for card_uid in newer:
                try:
                    text = _tagged(texts[card_uid], present.get(card_uid, ""))
                    remote.modify_contacts_sync([contacts_api.Contact.new_from_vcard_with_uid(text, card_uid)],
                                                contacts_api.BookOperationFlags.NONE, None)
                except Exception:
                    pass   # not confirmed below: it stays in Personal and is tried again
            deadline = time.monotonic() + CONFIRM_SECONDS
            while True:
                held = server_cards(record["url"], username, password)
                waiting = [card_uid for card_uid in texts if card_uid not in held
                           or (card_uid in newer and _newer(_rev(texts[card_uid]), held[card_uid]))]
                if not waiting or time.monotonic() > deadline:
                    break
                time.sleep(2)
            confirmed = [card_uid for card_uid in texts if card_uid not in waiting]
            if confirmed:
                local.remove_contacts_sync(confirmed, contacts_api.BookOperationFlags.NONE, None)
                moved(state, scope, "contacts", confirmed)
            if waiting:
                # Not a failure: nothing was lost, and the next pass tries again.
                status += (f", {len(confirmed)} of {len(texts)} contact(s) from Personal confirmed by the Luma "
                           f"address book, waiting for the rest; they stay in Personal for now (backup: {backup})")
                record["sorted"] = True       # what stays here is written down; the rest only waits
                state[key] = record
                return status
            sent = len(fresh) + len(newer)
            status += f", moved {sent} contact(s) from Personal (backup kept)" + (
                f", {len(texts) - sent} already in your account" if len(texts) > sent else "")
        record["migrated"] = True
        state[key] = record

    if remote_changed:
        try:
            _client(registry, uid, book).refresh_sync(None)
            status += ", refreshed"
        except Exception as error:
            status += f", refresh deferred ({getattr(error, 'message', error)})"
    state[key] = record
    return status


CONFIRM_SECONDS = 60
CARD_QUERY = (b'<?xml version="1.0" encoding="utf-8"?>'
              b'<card:addressbook-query xmlns:d="DAV:" xmlns:card="urn:ietf:params:xml:ns:carddav">'
              b'<d:prop><d:getetag/><card:address-data><card:prop name="UID"/><card:prop name="REV"/>'
              b'</card:address-data></d:prop></card:addressbook-query>')


def _rev(text: str) -> str:
    """A card's REV as digits only (20261127T101500Z and 2026-11-27T10:15:00Z compare alike)."""
    found = re.search(r"^REV[^:\r\n]*:([^\r\n]*)", re.sub(r"\r?\n[ \t]", "", text), re.MULTILINE | re.IGNORECASE)
    return re.sub(r"\D", "", found.group(1))[:14] if found else ""


def _stamped(text: str) -> str:
    """The card as one changed now: it replaces the account's, and the server's list tells when it has."""
    text = re.sub(r"^REV[^:\r\n]*:[^\r\n]*\r?\n", "", re.sub(r"\r?\n[ \t]", "", text), flags=re.MULTILINE | re.IGNORECASE)
    now = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return re.sub(r"^END:VCARD", f"REV:{now}\r\nEND:VCARD", text, flags=re.MULTILINE | re.IGNORECASE)


_TAG = re.compile(r"^X-EVOLUTION-WEBDAV-(?:ETAG|HREF)[^\r\n]*\r?\n", re.MULTILINE | re.IGNORECASE)


def _tagged(text: str, present: str) -> str:
    """The card with the tag of the one it replaces: with that of an earlier copy the server refuses it, every time."""
    text, present = (re.sub(r"\r?\n[ \t]", "", card) for card in (text, present))
    tags = "".join(_TAG.findall(present))
    return re.sub(r"^END:VCARD", lambda end: tags + end[0], _TAG.sub("", text), flags=re.MULTILINE | re.IGNORECASE) if tags else text


def _newer(mine: str, theirs: str) -> bool:
    return bool(mine) and bool(theirs) and mine > theirs


def server_cards(url: str, username: str, password: str) -> dict[str, str]:
    """UID -> REV of every card the server holds in the collection (RFC 6352 addressbook-query)."""
    from xml.etree import ElementTree
    from .connect_dav import request
    status, body = request("REPORT", url, username, password, CARD_QUERY, {"Depth": "1"})
    if status != 207:
        raise DavError(f"The contacts server could not list the Luma address book (HTTP {status}).")
    try:
        root = ElementTree.fromstring(body)
    except ElementTree.ParseError:
        raise DavError("The contacts server sent an unreadable list of the Luma address book.") from None
    held: dict[str, str] = {}
    for data in root.iter("{urn:ietf:params:xml:ns:carddav}address-data"):
        text = re.sub(r"\r?\n[ \t]", "", data.text or "")
        found = re.search(r"^UID[^:\r\n]*:([^\r\n]*)", text, re.MULTILINE | re.IGNORECASE)
        if found:
            held[found.group(1).strip()] = _rev(text)
    return held


def _legacy_calendar_password(registry, scope: str) -> str | None:
    """Before contacts, the calendar source held the device's only copy."""
    device = re.sub(r"[^a-z0-9]", "", scope.rsplit("|", 1)[-1].lower())[:12]
    source = registry.ref_source(f"luma-connect-{device}")
    if source is None:
        return None
    try:
        found = source.lookup_password_sync(None)
    except Exception:
        return None
    return (found[1] if isinstance(found, tuple) else found) or None


def disconnect_contacts(state: dict, scope: str, environment=None, save=lambda: None) -> str:
    """Copy Luma contacts into Personal on this device, then remove the address book here, once Personal holds
    every one of them. Cut off in between, it can be repeated."""
    try:
        data_server, book, contacts_api, _glib = _modules()
        registry = data_server.SourceRegistry.new_sync(None)
    except Exception:
        return "address book service unavailable; nothing changed on this device"
    uid = state.get(f"{scope}|contacts-dav", {}).get("source_uid")
    if not uid or registry.ref_source(uid) is None:
        return "no Luma address book on this device"
    back_home(state, scope, "contacts-dav")
    save()
    read = lambda client: {card.get_property("id"): _vcard(contacts_api, card) for card in _all_cards(client)}
    cards = read(_client(registry, uid, book))
    if cards and registry.ref_source(LOCAL_BOOK) is not None:
        local = _client(registry, LOCAL_BOOK, book)
        here = read(local)
        # The address book service refuses a card whose UID is there already.
        other = [card_uid for card_uid in cards if card_uid in here and contents(here[card_uid]) != contents(cards[card_uid])]
        if other:
            keep_here(environment, "personal-contacts", [here[card_uid] for card_uid in other])
        for put, uids in ((local.add_contacts_sync, [card_uid for card_uid in cards if card_uid not in here]),
                          (local.modify_contacts_sync, other)):
            if uids:
                put([contacts_api.Contact.new_from_vcard_with_uid(cards[card_uid], card_uid) for card_uid in uids],
                    contacts_api.BookOperationFlags.NONE, None)
        here = read(local)
        if not cards.keys() <= here.keys():
            return "Personal did not accept the copies; the Luma address book was kept"
        from .connect_dav import stored_password
        address, device_id = scope.rsplit("|", 1)
        record = state[f"{scope}|contacts-dav"]
        late, changed = {}, unsent("contacts", uid, environment)
        try:
            password = stored_password(device_id, address) or ""
            theirs = server_cards(record["url"], record.get("username") or "", password)
            if changed is not None:     # Evolution also gives up on a change the server refused, and says nothing
                changed |= {card_uid for card_uid, card in cards.items() if _newer(_rev(card), theirs.get(card_uid, ""))}
            late = behind("contacts", record, password, changed)
        except Exception:  # noqa: BLE001 - not reachable, or this registration isn't accepted any more
            theirs = None
        copied(state, scope, "contacts", {card_uid: contents(here[card_uid]) for card_uid in cards}, theirs, late, changed)
        save()
        default = registry.ref_default_address_book()
        if default is None or default.get_uid() == uid:
            registry.set_default_address_book(registry.ref_source(LOCAL_BOOK))
    registry.ref_source(uid).remove_sync(None)
    return f"copied {len(cards)} contact(s) into Personal and disconnected the Luma address book"
