# SPDX-License-Identifier: Apache-2.0
"""Account-scoped rich Notes synchronization with durable acknowledgement state."""
import hashlib
import json
from pathlib import Path
import time
import uuid

from . import notes_clearing, notes_merge, notes_versions
from .connect_notes import CONFLICT_SUFFIX, kept_version, note_etag, placed_here
from .connect_notes_clearing import OFFERED, Cleared, cleared_pages, deletion_stands, follow, pass_on
from .connect_notes_deletions import brought_back, follow_records, forget_listed, still_deleted
from .connect_sync import ConnectError, HubResponseError
from .notes_account import NotesBlobClient
from .notes_attachments import store_picture
from .notes_backend import NotesStore
from .notes_sync_metadata import (IDENTIFIER, blob_mime, blob_references, detail_blobs, digest, encoded, identifier,
                                  listed_attachments, payload, validate, SHA256)


class _Records:
    """What connect_notes_deletions asks of a sync, for this app's library and its acknowledgements."""
    address = token = ''

    def __init__(self, sync, store):
        self.sync, self.http, self.held, self.scope = sync, self, set(), f'notes-app|{sync.session.device_id}'
        rows = store.connection.execute("SELECT key,value FROM metadata WHERE key LIKE 'cloud-ack:%'").fetchall()
        self.record = {'notes':{key.removeprefix('cloud-ack:'):json.loads(value) for key,value in rows},
                       'deletions_read':bool(store.connection.execute(
                           "SELECT 1 FROM metadata WHERE key='cloud-deletions-read'").fetchone()),
                       'pulled_at':time.time(),     # every look goes back to the beginning
                       'cleared_looked':json.loads((store.connection.execute(
                           "SELECT value FROM metadata WHERE key='cloud-cleared-looked'").fetchone() or ('{}',))[0])}
        self.device_id,self.observed_at = sync.session.device_id,int(time.time()*1000)
        self.known, self.unrecorded = set(self.record['notes']), set()
        # Acknowledgements are in the library itself: one that has any has finished a sync of this account.
        self.record['finished'] = bool(self.known) or self.record['deletions_read']

    def get_json(self, url, *, token=''):
        return self.sync._request('GET', url.removeprefix('/api/hub/sync/'))

    def post_json(self, url, value, *, token=''):
        return self.sync._request('POST', url.removeprefix('/api/hub/sync/'), value)

    def etag_here(self, note):
        return note_etag(note.title,note.body,note.folder_id,note.favorite,listed_attachments({'runs':list(note.runs)}))

    def handwriting_or_voice_changed(self, store, mine, known):
        return bool(detail_blobs(mine.runs)) and self.unsent(store,mine,known)

    def unsent(self, store, mine, known):
        return known.get('sent') != self.sync._fingerprint(payload(store,mine))

    def save(self, store):
        """Acknowledgements of pages whose deletion was followed are done with."""
        with store.connection:
            store.connection.executemany('DELETE FROM metadata WHERE key=?',
                                         [('cloud-ack:'+note_id,) for note_id in self.known-set(self.record['notes'])])
            store.connection.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES('cloud-cleared-looked',?)",
                                     (json.dumps(self.record['cleared_looked'],sort_keys=True),))
            if not self.held:
                store.connection.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES('cloud-deletions-read','1')")


class BlobLater(ConnectError):
    """A blob this page uses is not on the Hub yet: the page waits for a later sync."""


class NotesLibrarySync:
    def __init__(self, session, client, directory, *, cancel=None):
        self.session = session.validate()
        if client.origin != self.session.hub:
            raise ConnectError('The Notes credential belongs to a different Hub.')
        self.client = client
        self.directory = Path(directory)
        self.blobs = NotesBlobClient(client)
        self.cancel = cancel

    def _check_cancelled(self):
        if self.cancel is not None and self.cancel.is_set():
            raise ConnectError('Sync paused. Your local notes are kept.')

    def _request(self, method, path, value=None):
        self._check_cancelled()
        return self.client.request(method, '/api/hub/sync/' + path,
                                   token=self.session.access_token, payload=value)

    @staticmethod
    def _ack(store, note_id):
        row = store.connection.execute('SELECT value FROM metadata WHERE key=?',
                                       ('cloud-ack:' + note_id,)).fetchone()
        return json.loads(row[0]) if row else None

    @staticmethod
    def _remember(store, note_id, value, at, page=None):
        """``at``: when this version was written. The versions before it are kept with it (notes_versions), and the
        ``page`` itself for the next merge."""
        before = NotesLibrarySync._ack(store, note_id)
        if page is not None or not before or (before['etag'],before['meta_etag']) != (value['etag'],value['meta_etag']):
            notes_versions.put_page(store.connection, note_id, page, value['etag'], value['meta_etag'])
        value = {**value, **notes_versions.following(before, value['etag'], at)}
        store.connection.execute('INSERT OR REPLACE INTO metadata(key,value) VALUES(?,?)',
                                 ('cloud-ack:' + note_id, json.dumps(value, allow_nan=False)))

    def _attachments(self, item, *, upload, store=None, force=False):
        for name, run in blob_references(item['meta']).items():
            self._check_cancelled()
            sha = name.split('.', 1)[0]
            # Pictures and ink layers live in attachments/, files and recordings in files/.
            folder = self.directory / ('files' if run['style'] == 'file' else 'attachments')
            from .notes_files import file_path
            target = file_path(name,folder)
            if upload:
                cache_key = 'cloud-blob:' + sha
                if store is not None and not force:
                    row = store.connection.execute('SELECT value FROM metadata WHERE key=?',(cache_key,)).fetchone()
                    if row and 0 <= time.time()-float(row[0]) < 600:
                        continue
                with target.open('rb') as stream:
                    data = stream.read(self.blobs.MAX_BYTES + 1)
                if run['style'] == 'file' and len(data) != run['size']:
                    raise ConnectError('A Notes attachment changed on this computer. The page has not been uploaded.')
                self.blobs.transfer('PUT', sha, self.session.access_token, data=data, mime=blob_mime(run))
                if store is not None:
                    with store.connection:
                        store.connection.execute('INSERT OR REPLACE INTO metadata(key,value) VALUES(?,?)',(cache_key,str(time.time())))
                        store.connection.execute('DELETE FROM metadata WHERE key=?',('cloud-blob-pending:'+sha,))
            else:
                if target.is_file():
                    with target.open('rb') as stream:
                        data = stream.read(self.blobs.MAX_BYTES + 1)
                    if (len(data) <= self.blobs.MAX_BYTES and hashlib.sha256(data).hexdigest() == sha
                            and (run['style'] != 'file' or len(data) == run['size'])):
                        continue
                try:
                    data = self.blobs.transfer('GET', sha, self.session.access_token)
                except HubResponseError as error:
                    if error.status == 404:
                        # The device that has it has not sent it yet; this page alone waits.
                        raise BlobLater('A Notes page is waiting for an attachment from another device.') from None
                    raise
                if run['style'] == 'ink':
                    from .notes_ink import store_ink
                    if store_ink(data, folder) != name:
                        raise ConnectError('The downloaded Notes handwriting has an invalid format.')
                elif run['style'] == 'file':
                    if len(data) != run['size']:
                        raise ConnectError('The downloaded Notes file has an invalid size.')
                    self._store_bytes(target, data)
                elif store_picture(data, folder) != name:
                    raise ConnectError('The downloaded Notes picture has an invalid format.')

    @staticmethod
    def _store_bytes(target, data):
        import os, tempfile
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix='.download-', dir=target.parent)
        try:
            with os.fdopen(fd, 'wb') as output:
                output.write(data); output.flush(); os.fsync(output.fileno())
            os.replace(temporary, target)
            directory_fd = os.open(target.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def _validate_remote(self, item):
        if not isinstance(item, dict):
            raise ConnectError('The Hub returned an invalid Notes page.')
        try:
            identifier(item['id']); identifier(item.get('folder_id'), optional=True)
            if (not all(isinstance(item.get(key), str) for key in ('title','body','created_at','modified_at'))
                    or type(item.get('favorite')) is not bool or not isinstance(item.get('attachments'), list)):
                raise ValueError()
            if len(item['title']) > 240 or len(item['body'].encode('utf-16-le'))//2 > 256 * 1024:
                raise ValueError()
            legacy = item.get('meta') is None
            if legacy and (item['attachments'] or '\ufffc' in item['body']):
                raise ValueError()
            meta = validate(item['body'], item['meta'] if not legacy else {
                'version':1, 'runs':[], 'mark':None, 'order':0, 'parent':None})
            # Recordings and ink are named by the details alone (notes_sync_metadata.detail_blobs), which
            # older Notes never see; a recording also listed in attachments is the same page.
            refs = listed_attachments(meta)
            listed = item['attachments']
            extra = set(listed) - set(refs) if isinstance(listed, list) and all(isinstance(sha, str) for sha in listed) else None
            if extra is None or not extra <= set(detail_blobs(meta['runs'])) or listed != sorted(set(refs) | extra):
                raise ValueError()
            if note_etag(item['title'], item['body'], item.get('folder_id'), item['favorite'], listed) != item['etag']:
                raise ValueError()
            if (item.get('meta_etag') is not None if legacy else
                    not isinstance(item.get('meta_etag'), str) or not SHA256.fullmatch(item['meta_etag'])):
                raise ValueError()
            return {key:item[key] for key in ('id','title','body','folder_id','favorite','created_at','modified_at','attachments')} | {
                'meta':meta, 'folder_name':str(item.get('folder_name') or ''),
                'etag':item['etag'], 'meta_etag':item.get('meta_etag')}
        except (KeyError, TypeError, ValueError):
            raise ConnectError('A cloud page uses unsupported or invalid Notes metadata. Local notes are unchanged.') from None

    @staticmethod
    def _fingerprint(item):
        return digest({key:value for key,value in item.items() if key not in ('etag','meta_etag','base_etag','base_meta_etag')})

    @staticmethod
    def _content(item):
        return digest({key:item[key] for key in ('title','body','folder_id','favorite','attachments','meta')})

    def _write(self, store, item, expected, *, copy=False, guard=None, placed=None, onto=None):
        """Keep page content, formatting, mark, order and receipt atomically. ``placed``: where this device moved
        the page (connect_notes.placed_here); it goes up after. ``onto``: the Hub's version, where ``item`` is
        that one merged with the page here; it goes up too."""
        synced = onto or item
        if placed:
            item = {**item,**{key:placed[key] for key in ('folder_id','favorite') if key in placed},
                    'meta':{**item['meta'],**{key:placed[key] for key in ('mark','order','parent') if key in placed}}}
        self._attachments(item, upload=False)
        store._backup_before_v70_write()
        if any(run['style']=='file' for run in item['meta']['runs']):
            store._backup_before_v70_write('files')
        if any(run['style'] in ('ink','place') for run in item['meta']['runs']):
            store._backup_before_v70_write('ink')
        connection = store.connection
        connection.execute('BEGIN IMMEDIATE')
        try:
            current = connection.execute('SELECT * FROM notes WHERE id=?', (item['id'],)).fetchone()
            current_note = store.get_note(item['id']) if current else None
            if (self._fingerprint(payload(store, current_note)) if current_note else None) != expected:
                connection.rollback()
                return False
            if guard and store.has_kept_version(guard):
                connection.rollback()
                return True
            target_id = str(uuid.uuid4()) if copy else item['id']
            title = item['title'][:227] + ' (other copy)' if copy else item['title']
            folder = item.get('folder_id')
            if folder is not None:
                connection.execute('INSERT OR IGNORE INTO folders(id,name,favorite,sort_order,expanded) VALUES(?,?,0,0,1)',
                                   (folder, item['folder_name'].strip()[:240] or 'Notes'))
            values = (target_id, title, item['body'], encoded(item['meta']['runs']).decode(),
                      item['created_at'],item['modified_at'],folder,int(item['favorite']),item['meta']['order'])
            connection.execute('''INSERT INTO notes(id,title,body,runs_json,created_at,modified_at,folder_id,favorite,sort_order)
                VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET title=excluded.title,body=excluded.body,
                runs_json=excluded.runs_json,created_at=excluded.created_at,modified_at=excluded.modified_at,
                folder_id=excluded.folder_id,favorite=excluded.favorite,sort_order=excluded.sort_order,deleted_at=NULL''', values)
            mark_key = 'mark:note:' + target_id
            if item['meta']['mark'] is None:
                connection.execute('DELETE FROM metadata WHERE key=?', (mark_key,))
            else:
                connection.execute('INSERT OR REPLACE INTO metadata(key,value) VALUES(?,?)',
                                   (mark_key, encoded(item['meta']['mark']).decode()))
            connection.execute('INSERT OR REPLACE INTO metadata(key,value) VALUES(?,?)',
                               ('cloud-parent:' + target_id,json.dumps(None if copy else item['meta']['parent'])))
            if not copy:
                connection.execute('DELETE FROM metadata WHERE key=?', ('cleared:' + target_id,))
                self._remember(store, target_id, {'etag':synced['etag'],'meta_etag':synced['meta_etag'],
                                                 'sent':'' if placed or onto else self._fingerprint(item),
                                                 'content':self._content(synced)},synced['modified_at'],page=synced)
            if guard:
                connection.execute('INSERT OR IGNORE INTO kept_versions(version,kept_at) VALUES(?,?)',
                                   (guard, item['modified_at']))
            connection.commit()
            return True
        except Exception:
            connection.rollback()
            raise

    def _merged(self, store, mine, known, item):
        """The Hub's version with what was changed here since the last one both had, or None (notes_merge). A page
        edited live merges in its document."""
        if store.page_state(mine.id) is not None:
            return None
        base = notes_versions.page(store,mine.id,known['etag'],known['meta_etag']) if known else None
        merged = notes_merge.items(base,payload(store,mine),item,place='mine' if known else 'theirs')
        if merged is None or merged is item:
            return merged
        try:
            return {**merged,'attachments':listed_attachments(validate(merged['body'],merged['meta']))}
        except (KeyError, TypeError, ValueError):
            return None

    def run(self):
        cap = self._request('GET', 'capabilities')
        if any(cap.get(key,0) < minimum for key,minimum in (('notes_delta',1),('notes_meta',2),('notes_files',1),('notes_layout',2))):
            raise ConnectError('This Hub needs an update before it can safely sync this version of Notes.')
        reply = self._request('GET','notes')
        items = reply.get('items')
        if not isinstance(items,list) or len(items) >= 5000:
            raise ConnectError('The Hub did not return a complete Notes library. Local notes are unchanged.')
        # A page this version cannot read (a newer Notes wrote it) is left as it is, here and on the Hub,
        # and never stops the rest of the library: it is neither taken, uploaded over, nor removed here.
        remote, held = {}, set()
        for raw in items:
            try:
                item = self._validate_remote(raw)
            except ConnectError:
                note_id = raw.get('id') if isinstance(raw, dict) else None
                if not isinstance(note_id, str) or not IDENTIFIER.fullmatch(note_id):
                    raise
                held.add(note_id)
                continue
            remote[item['id']] = item
        unreadable = set(held)
        if len(remote) + len(held) != len(items) or remote.keys() & held:
            raise ConnectError('The Hub returned duplicate Notes identifiers.')
        store = NotesStore(self.directory / 'notes.sqlite3')
        records = _Records(self,store)
        pending = 0
        try:
            for key,value in store.connection.execute("SELECT key,value FROM metadata WHERE key LIKE 'cloud-blob-pending:%'").fetchall():
                run = json.loads(value)
                self._attachments({'meta':{'runs':[run]}},upload=True,store=store,force=True)
            from .notes_layout_sync import NotesLayoutSync
            NotesLayoutSync(self._request).run(store,publish=False)
            cleared = cleared_pages(store)
            back = brought_back(records,store,{**cleared,**{note.id:note for note in store.list_notes(deleted=True)}},remote)
            for note_id,item in remote.items():
                if note_id in records.held:
                    continue
                try:
                    mine = store.get_note(note_id)
                except KeyError:
                    mine = None
                expected = self._fingerprint(payload(store,mine)) if mine else None
                known = self._ack(store,note_id)
                changed_remote = not known or (known['etag'],known['meta_etag']) != (item['etag'],item['meta_etag'])
                if not changed_remote and note_id not in back:
                    continue
                if mine is not None and mine.deleted_at is not None:
                    if still_deleted(records,store,mine,item,back=note_id in back):
                        with store.connection:     # The deletion goes up below.
                            self._remember(store,note_id,{'etag':item['etag'],'meta_etag':item['meta_etag'],'sent':expected,'content':self._content(item)},item['modified_at'])
                        continue
                    try:
                        self._write(store,item,expected)
                    except BlobLater:
                        held.add(note_id)
                    continue
                if mine is None and note_id in cleared and deletion_stands(records,store,cleared[note_id],item,back=note_id in back):
                    with store.connection:     # The deletion goes up below.
                        self._remember(store,note_id,{'etag':item['etag'],'meta_etag':item['meta_etag'],'sent':'','content':self._content(item)},item['modified_at'])
                    continue
                mine_content = self._content(payload(store,mine)) if mine else None
                try:
                    if mine and known and mine_content != self._content(item) and notes_versions.is_past(known,item):
                        # The Hub is behind this page (it went back, or was sent an older copy): it goes up again.
                        with store.connection:
                            self._remember(store,note_id,dict(known,etag=item['etag'],meta_etag=item['meta_etag'],sent=''),item['modified_at'])
                    elif mine and not known and records.etag_here(mine) != item['etag']:
                        # Nothing says which is the later one: the Hub's is the page, this one stays beside it.
                        self._attachments(item,upload=False)
                        if store.get_note(note_id) != mine:
                            continue
                        store.keep_other_copy(kept_version(note_id,records.etag_here(mine)),title=mine.title[:227]+CONFLICT_SUFFIX,
                                              body=mine.body,runs=mine.runs,folder_id=mine.folder_id)
                        self._write(store,item,expected)
                    elif mine and mine_content != (known or {}).get('content') and mine_content != self._content(item):
                        meta = payload(store,mine)['meta']
                        placed = placed_here(mine,meta,listed_attachments(meta),known and {'etag':known['etag'],'meta':known['meta_etag']},
                                             item,[folder.id for folder in store.list_folders()])
                        if placed is not None:
                            self._write(store,item,expected,placed=placed)
                            continue
                        merged = self._merged(store,mine,known,item)
                        if merged is not None:
                            self._write(store,merged,expected,onto=None if merged is item else item)
                            continue
                        # Keep the remote version exactly before rebasing local changes.
                        guard = note_id + '|' + item['etag'] + '|' + (item['meta_etag'] or 'plain')
                        if not store.has_kept_version(guard):
                            if not self._write(store,item,expected,copy=True,guard=guard):
                                continue
                        with store.connection:
                            self._remember(store,note_id,{'etag':item['etag'],'meta_etag':item['meta_etag'],'sent':'','content':self._content(item)},item['modified_at'],page=item)
                    elif mine is None or expected != self._fingerprint(item):
                        self._write(store,item,expected)
                    else:
                        with store.connection:
                            self._remember(store,note_id,{'etag':item['etag'],'meta_etag':item['meta_etag'],'sent':expected,'content':self._content(item)},item['modified_at'],page=item)
                except BlobLater:
                    held.add(note_id)
            self._parents(store)
            # Pages the Hub has a deletion record for, the same way the system's sync follows them.
            follow_records(records,store,{**remote,**dict.fromkeys(held)},None,cut_short=False)
            forget_listed(store,remote,{note.id for note in store.list_notes()})
            if cap.get(OFFERED):
                follow(records,store)
            records.save(store)
            waiting = held - unreadable
            held |= records.held
            live = store.list_notes()
            missing = [note for note in live if note.id not in remote and note.id not in held and self._ack(store,note.id)]
            if not remote and sum(note.id not in records.unrecorded for note in missing) >= 3:
                raise ConnectError('The cloud returned an empty library unexpectedly. No local pages were removed.')
            for note in missing:
                known = self._ack(store,note.id)
                if note.id in records.unrecorded or known['sent'] != self._fingerprint(payload(store,note)):
                    # Changed here, or the Hub has neither the page nor a deletion of it (it went back to an
                    # earlier copy): it goes up against the version last seen, never as a new page.
                    with store.connection:
                        self._remember(store,note.id,dict(known,sent=''),known.get('at') or note.modified_at)
                    continue
                store.soft_delete_note(note.id)
                with store.connection:
                    store.connection.execute('DELETE FROM metadata WHERE key=?',('cloud-ack:'+note.id,))
            # Only explicit local trash entries become remote deletions.
            for note in (*store.list_notes(deleted=True),*cleared_pages(store).values()):
                known = self._ack(store,note.id)
                if known is None or note.id in held:
                    continue
                result = self._request('POST','notes/changes',{'device_id':self.session.device_id,'observed_at':int(time.time()*1000),
                    'upserts':[],'deletes':[{'id':note.id,'base_etag':known['etag'],'base_meta_etag':known['meta_etag']}]})
                if note.id in result.get('deleted',[]):
                    if type(result.get('revision')) is int:
                        etag = note.etag if isinstance(note,Cleared) else records.etag_here(note)
                        store.remember_account_deletions({note.id:{'scope':records.scope,'rev':result['revision'],
                            'etag':etag,'at':note.deleted_at,'kept':'edited' if etag!=known['etag'] else '','synced':known['etag']}})
                    with store.connection:
                        store.connection.execute('DELETE FROM metadata WHERE key=?',('cloud-ack:'+note.id,))
            notes_clearing.offered(store,notes_clearing.STANDALONE if cap.get(OFFERED) else None)
            if cap.get(OFFERED):
                pass_on(records,store)
            batch, batch_bytes = [], 0
            def publish():
                nonlocal pending, batch, batch_bytes
                if not batch:
                    return
                result = self._request('POST','notes/changes',{'device_id':self.session.device_id,'observed_at':int(time.time()*1000),
                    'upserts':[change for change,_sent in batch],'deletes':[],**({'deletions':1} if cap.get('notes_deletions') else {})})
                accepted,conflicts,missing = result.get('accepted'),result.get('conflicts',[]),result.get('missing_blobs',[])
                if not isinstance(accepted,list) or not isinstance(conflicts,list) or not isinstance(missing,list):
                    raise ConnectError('The Hub returned an invalid Notes receipt.')
                receipts = {row.get('id'):row for row in accepted if isinstance(row,dict)}
                refused = {row.get('id') for row in conflicts if isinstance(row,dict)}
                references = {name.split('.',1)[0]:run for change,_sent in batch for name,run in blob_references(change['meta']).items()}
                with store.connection:
                    for sha in missing:
                        if sha not in references:
                            raise ConnectError('The Hub requested an attachment outside this change.')
                        store.connection.execute('INSERT OR REPLACE INTO metadata(key,value) VALUES(?,?)',
                                                 ('cloud-blob-pending:'+sha,json.dumps(references[sha])))
                for sha in missing:
                    self._attachments({'meta':{'runs':[references[sha]]}},upload=True,store=store,force=True)
                for change,sent in batch:
                    note_id = change['id']
                    if note_id in refused:
                        pending += 1
                        continue
                    receipt = receipts.get(note_id)
                    if (not receipt or not isinstance(receipt.get('meta_etag'),str) or not SHA256.fullmatch(receipt['meta_etag'])
                            or receipt.get('etag') != note_etag(change['title'],change['body'],change['folder_id'],change['favorite'],change['attachments'])):
                        raise ConnectError('The Hub did not confirm this Notes page.')
                    with store.connection:
                        self._remember(store,note_id,{'etag':receipt['etag'],'meta_etag':receipt['meta_etag'],'sent':sent,'content':self._content(change)},change['modified_at'],page=change)
                batch, batch_bytes = [], 0
            # An earlier Notes kept only the acknowledgements: the pages themselves are added, once.
            first = not store.connection.execute("SELECT 1 FROM metadata WHERE key='cloud-pages-kept'").fetchone()
            for note in store.list_notes():
                if note.id in held:
                    continue   # This page's cloud version is not here yet: nothing goes up over it.
                item = payload(store,note)
                sent = self._fingerprint(item)
                known = self._ack(store,note.id)
                if known and known.get('sent') == sent:
                    if first and digest(item['meta']) == known['meta_etag']:
                        with store.connection:
                            notes_versions.put_page(store.connection,note.id,item,known['etag'],known['meta_etag'])
                    continue
                change = dict(item,base_etag=(known or {}).get('etag'),base_meta_etag=(known or {}).get('meta_etag'))
                size = len(encoded(change))
                if batch and (len(batch)>=200 or batch_bytes+size>4*1024*1024):
                    publish()
                self._attachments(item,upload=True,store=store)
                batch.append((change,sent));batch_bytes += size
            publish()
            with store.connection:
                store.connection.execute("INSERT OR IGNORE INTO metadata(key,value) VALUES('cloud-pages-kept','1')")
            NotesLayoutSync(self._request).run(store)
            if pending:
                raise ConnectError('Notes changed on another device during sync. The next sync will preserve both versions.')
            if unreadable:
                count = len(unreadable)
                return (f'Notes synced. {count} cloud page{"s" if count != 1 else ""} need{"s" if count == 1 else ""} '
                        'a newer version of Notes and stay as they are.')
            if waiting:
                return 'Notes synced. Some pages are waiting for attachments from another device.'
            if records.held:
                return 'Notes synced. Some pages are waiting for an answer from Luma Hub.'
            return 'Notes synced'
        finally:
            store.close()

    @staticmethod
    def _parents(store):
        rows = store.connection.execute("SELECT key,value FROM metadata WHERE key LIKE 'cloud-parent:%'").fetchall()
        parents = store.note_parents()
        desired = {key.removeprefix('cloud-parent:'):json.loads(value) for key,value in rows}
        for child,parent in desired.items():
            if parent is None:
                parents.pop(child,None)
            else:
                parents[child] = parent
        for child,parent in desired.items():
            note = store.get_note(child)
            if parent is not None:
                try:
                    ancestor = store.get_note(parent)
                except KeyError:
                    if parent in store.cleared_pages():
                        desired[child] = None
                        parents.pop(child,None)
                        continue
                    raise ConnectError('A cloud page is waiting for its parent. It has not been uploaded.') from None
                if ancestor.deleted_at is not None or ancestor.folder_id != note.folder_id:
                    desired[child] = None     # Deleted or moved away meanwhile: the page is in its folder itself.
                    parents.pop(child,None)
            current,visited = child,set()
            while current in parents:
                if current in visited:
                    raise ConnectError('The cloud Notes hierarchy contains a cycle.')
                visited.add(current)
                current = parents[current]
        with store.connection:
            for child,parent in desired.items():
                store.connection.execute('DELETE FROM note_hierarchy WHERE child_id=?',(child,))
                if parent is not None:
                    store.connection.execute('INSERT INTO note_hierarchy(child_id,parent_id) VALUES(?,?)',(child,parent))
                store.connection.execute('DELETE FROM metadata WHERE key=?',('cloud-parent:'+child,))
