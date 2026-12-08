#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Two devices, one local Hub: handwriting and a recording travel, and both devices end on the same ink.

Runs the Hub's own code (server/local-hub of a Hub tree, the live one's copy with node_modules) on a
local port, enrols two devices, and syncs two Notes libraries through it with the real HTTP client.
Set LUMA_HUB_TREE to that tree; skipped otherwise.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from luma_appkit.ink import InkLayer, StrokeBuilder
from prairie_apps.connect_notes import NotesDeltaSync, note_etag
from prairie_apps.connect_sync import HubClient
from prairie_apps.notes_backend import NotesStore
from prairie_apps.notes_ink import ink_run, read_layer, write_run

TREE = os.environ.get("LUMA_HUB_TREE", "")
DEVICES = ("abcdef01-1111-1111-1111-111111111111", "abcdef02-2222-2222-2222-222222222222",
           "abcdef03-3333-3333-3333-333333333333")  # the third: the standalone app (a Notes-only credential)

LAUNCHER = r"""
import http from 'node:http';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { randomBytes } from 'node:crypto';
const tree = process.argv[2];
const { HubStore, random } = await import(tree + '/server/local-hub/store.mjs');
const { createService } = await import(tree + '/server/local-hub/service.mjs');
const local = 'http://localhost:18080/realms/luma-connect-local';
const discovery = {issuer: local, authorization_endpoint: local + '/auth', token_endpoint: local + '/token',
  introspection_endpoint: local + '/introspect', jwks_uri: local + '/certs', end_session_endpoint: local + '/logout',
  response_types_supported: ['code'], subject_types_supported: ['public'], id_token_signing_alg_values_supported: ['RS256'],
  grant_types_supported: ['authorization_code', 'refresh_token']};
globalThis.fetch = async url => {
  const href = typeof url === 'string' ? url : url.href;
  if (href.endsWith('/.well-known/openid-configuration')) return Response.json(discovery);
  if (href === discovery.introspection_endpoint) return Response.json({active: true, iss: local, sub: 'alice',
    client_id: 'luma-connect-hub-web-dev', aud: 'luma-connect-hub-api', scope: 'openid', exp: Math.floor(Date.now() / 1000) + 3600});
  throw new Error('unexpected network call to ' + href);
};
const dir = mkdtempSync(join(tmpdir(), 'luma-notes-roundtrip-'));
const store = new HubStore(join(dir, 'hub.sqlite'), randomBytes(32));
const handle = await createService({config: {issuer: local, client_id: 'luma-connect-hub-web-dev', audience: 'luma-connect-hub-api',
  redirect_uri: 'http://localhost:3000/api/auth/callback/luma-connect', logout_redirect_uri: 'http://localhost:3000/account/sign-in'},
  secret: 'local-development-secret', store, bountyIds: [], localDev: true, calendarRoot: mkdtempSync(join(tmpdir(), 'luma-dav-'))});
const cookie = store.createSession(local, 'alice', 'alice', {access_token: random(), refresh_token: random(), expires_at: Date.now() + 3600000}, Date.now() + 3600000);
const user = store.session(cookie).user_id;
const tokens = JSON.parse(process.argv[3]).map((id, i) => { const {code} = store.enrol(user);
  return store.enrolDevice(code, id, 'Device', i === 2 ? 'notes' : 'all').token; });
const server = http.createServer(async (req, res) => {
  const chunks = []; for await (const chunk of req) chunks.push(chunk);
  const body = chunks.length ? Buffer.concat(chunks) : undefined;
  const response = await handle(new Request('http://localhost:3000' + req.url, {method: req.method, headers: req.headers,
    ...(body && req.method !== 'GET' && req.method !== 'HEAD' ? {body} : {})}));
  const bytes = Buffer.from(await response.arrayBuffer());
  res.writeHead(response.status, Object.fromEntries(response.headers));
  res.end(req.method === 'HEAD' ? undefined : bytes);
});
server.listen(0, '127.0.0.1', () => console.log(JSON.stringify({port: server.address().port, tokens, dir})));
process.stdin.on('end', () => { server.close(); store.close(); process.exit(0); }); process.stdin.resume();
"""


def ogg_opus(seed: int) -> bytes:
    def page(flags: int, body: bytes) -> bytes:
        return b"OggS" + bytes([0, flags]) + bytes(20) + bytes([1, len(body)]) + body
    head = b"OpusHead" + bytes([1, 1, 0x38, 0x01, 0x80, 0xBB, 0, 0, 0, 0, 0])
    return page(2, head) + page(0, bytes([seed]) * 120)


def stroke(x: float, y: float):
    builder = StrokeBuilder("pen", "ink", 2.0)
    for step in range(6):
        builder.add(x + step * 4, y + step, 0.5, 0.0, step * 16)
    return builder.finish()


@unittest.skipUnless(TREE and Path(TREE, "server/local-hub/store.mjs").is_file(), "LUMA_HUB_TREE not set")
class TwoDeviceRoundTrip(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="notes-roundtrip-"))
        launcher = self.tmp / "hub.mjs"
        launcher.write_text(LAUNCHER)
        self.hub = subprocess.Popen(["node", str(launcher), os.path.abspath(TREE), json.dumps(DEVICES)],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        while True:
            line = self.hub.stdout.readline()
            if not line:
                self.fail("the local Hub did not start")
            if line.startswith("{"):
                break
        info = json.loads(line)
        self.address, self.tokens = f"http://127.0.0.1:{info['port']}", info["tokens"]
        self.http = HubClient(timeout=20)
        self.states = [{}, {}]
        self.roots = [self.tmp / "a" / "notes", self.tmp / "b" / "notes", self.tmp / "c" / "notes"]
        self.stores = [NotesStore(root / "notes.sqlite3") for root in self.roots]

    def tearDown(self) -> None:
        for store in self.stores:
            store.close()
        self.hub.stdin.close()
        self.hub.wait(timeout=20)
        self.hub.stdout.close()

    def sync(self, device: int) -> str:
        delta = NotesDeltaSync(address=self.address, token=self.tokens[device], device_id=DEVICES[device],
                               http=self.http, state=self.states[device], scope=f"{self.address}|{device}",
                               store_path=self.roots[device] / "notes.sqlite3", observed_at=1,
                               attachments=self.roots[device] / "attachments")
        self.assertTrue(delta.supported())
        return delta.run()

    def standalone(self) -> str:
        from prairie_apps.notes_account import NotesHubClient, NotesSession
        from prairie_apps.notes_library_sync import NotesLibrarySync
        client = NotesHubClient(self.address)
        session = NotesSession(DEVICES[2], self.tokens[2], "c" * 64, "Standalone", self.address)
        return NotesLibrarySync(session, client, self.roots[2]).run()

    def draw(self, device: int, note_id: str, *points) -> None:
        store, attachments = self.stores[device], self.roots[device] / "attachments"
        note = store.get_note(note_id)
        layer = read_layer(ink_run(note.runs), attachments) or InkLayer(width=600.0, device=f"d{device}")
        for x, y in points:
            layer.add(stroke(x, y))
        runs = tuple(run for run in note.runs if run.get("style") != "ink") + (write_run(layer, attachments),)
        store.update_note(note_id, title=note.title, body=note.body, runs=runs)

    def host(self) -> dict:
        reply = self.http.get_json(f"{self.address}/api/hub/sync/notes", token=self.tokens[0])
        return {item["id"]: item for item in reply["items"]}

    def test_ink_and_a_recording_round_trip_and_both_devices_converge(self) -> None:
        from prairie_apps.notes_recording import keep_recording
        a = self.stores[0]
        made = self.tmp / "New recording.ogg"
        voice = ogg_opus(7)
        made.write_bytes(voice)
        recording = keep_recording(made, [0.2, 0.8], 1.5, directory=self.roots[0] / "files")
        body = "Plan\n￼\n"
        note = a.create_note(title="Meeting")
        a.update_note(note.id, title="Meeting", body=body, runs=(dict(recording, start=5, end=6, style="file"),))
        self.draw(0, note.id, (10, 10))
        self.assertIn("sent 1", self.sync(0))

        item = self.host()[note.id]
        self.assertEqual(item["attachments"], [], "older Notes see no new attachments")
        self.assertEqual(item["etag"], note_etag("Meeting", body, None, False, []))
        styles = sorted(run["style"] for run in item["meta"]["runs"])
        self.assertEqual(styles, ["file", "ink"])
        for run in item["meta"]["runs"]:
            self.assertTrue(self.http.exists(f"{self.address}/api/hub/sync/notes/blobs/{run['src'][:64]}",
                                             token=self.tokens[1]), run["style"])

        self.assertIn("received 1", self.sync(1))
        b_note = self.stores[1].get_note(note.id)
        self.assertEqual(b_note.runs, a.get_note(note.id).runs)
        self.assertEqual((self.roots[1] / "files" / recording["src"]).read_bytes(), voice)

        # Both write offline, then sync in turn: the layers merge, nobody gets an "(other copy)".
        self.draw(0, note.id, (40, 60))
        self.draw(1, note.id, (80, 120), (90, 140))
        for device in (0, 1, 0, 1):
            self.sync(device)
        runs = [ink_run(store.get_note(note.id).runs) for store in self.stores[:2]]
        self.assertEqual(runs[0], runs[1], "both devices hold the same snapshot")
        self.assertEqual(ink_run(self.host()[note.id]["meta"]["runs"]), runs[0])
        layer = read_layer(runs[0], self.roots[0] / "attachments")
        self.assertEqual(len(layer.items), 4)
        self.assertEqual([n.title for n in self.stores[0].list_notes()], ["Meeting"])
        self.assertEqual([n.title for n in self.stores[1].list_notes()], ["Meeting"])
        self.assertEqual((self.sync(0), self.sync(1)), ("notes: unchanged", "notes: unchanged"))

    def test_the_standalone_app_carries_ink_and_recordings_like_the_os_notes(self) -> None:
        from prairie_apps.notes_recording import keep_recording
        a, c = self.stores[0], self.stores[2]
        made = self.tmp / "New recording.ogg"
        voice = ogg_opus(9)
        made.write_bytes(voice)
        recording = keep_recording(made, [0.4], 1.0, directory=self.roots[0] / "files")
        body = "Plan\n\ufffc\n"
        note = a.create_note(title="Sketch")
        a.update_note(note.id, title="Sketch", body=body, runs=(dict(recording, start=5, end=6, style="file"),))
        self.draw(0, note.id, (10, 10))
        self.assertIn("sent 1", self.sync(0))

        self.assertEqual(self.standalone(), "Notes synced")
        mine = c.get_note(note.id)
        self.assertEqual(ink_run(mine.runs), ink_run(a.get_note(note.id).runs))
        self.assertEqual((self.roots[2] / "files" / recording["src"]).read_bytes(), voice)

        # The standalone app draws and syncs; the OS Notes takes its layer.
        self.draw(2, note.id, (60, 80))
        self.assertEqual(self.standalone(), "Notes synced")
        item = self.host()[note.id]
        self.assertEqual(item["attachments"], [], "the standalone app lists no ink or recordings either")
        self.assertEqual(ink_run(item["meta"]["runs"]), ink_run(c.get_note(note.id).runs))
        self.assertIn("received 1", self.sync(0))
        runs = ink_run(a.get_note(note.id).runs)
        self.assertEqual(runs, ink_run(c.get_note(note.id).runs))
        self.assertEqual(len(read_layer(runs, self.roots[0] / "attachments").items), 2)


if __name__ == "__main__":
    unittest.main()
