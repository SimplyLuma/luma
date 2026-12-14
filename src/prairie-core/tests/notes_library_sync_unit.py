# SPDX-License-Identifier: Apache-2.0
"""Notes sync failure boundaries and preservation of concurrent local edits."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import threading
from prairie_apps.connect_sync import ConnectError, HubResponseError
from prairie_apps.notes_account import NotesHubClient, NotesSession
from prairie_apps.notes_backend import NotesStore
from prairie_apps.notes_library_sync import NotesLibrarySync
from prairie_apps.notes_sync_metadata import payload, version


class FixtureClient:
    origin = 'http://127.0.0.1:3017'
    def __init__(self):
        self.items=[]
        self.cap={'notes_delta':1,'notes_meta':2,'notes_files':1,'notes_layout':2}
    def request(self,method,path,*,token,payload=None):
        if path.endswith('/capabilities'):return self.cap
        if path.endswith('/collections/notes-layout') and method=='GET':return {'items':[],'revision':0}
        if path.endswith('/notes') and method=='GET':return {'items':self.items}
        raise AssertionError('No mutation should occur before the failing boundary')


class HubFake:
    """A Hub that takes changes and blobs (unit scale): what the standalone app sends and fetches."""
    MAX_BYTES=20*1024*1024
    def __init__(self,client):
        self.client,self.changes,self.blobs,self.types=client,[],{},{}
        self.layout={'items':[],'revision':0}
    def request(self,method,path,*,token,payload=None):
        if path.endswith('/capabilities'):return self.client.cap
        if path.endswith('/collections/notes-layout'):
            if method=='POST':
                items={item['uid']:item for item in self.layout['items']}
                for change in payload['changes']:
                    if change['op']=='delete':items.pop(change['uid'],None)
                    else:items[change['uid']]={'uid':change['uid'],'data':change['data']}
                self.layout={'items':list(items.values()),'revision':self.layout['revision']+1}
            return self.layout
        if path.endswith('/notes') and method=='GET':return {'items':self.client.items}
        if '/notes?since=' in path:return {'items':[],'complete':True,'revision':0}
        if path.endswith('/notes/changes'):
            from prairie_apps.connect_notes import note_etag
            from prairie_apps.notes_sync_metadata import blob_references, digest
            self.changes.append(payload)
            missing=sorted({name.split('.',1)[0] for change in payload['upserts'] for name in blob_references(change['meta'])}-set(self.blobs))
            return {'accepted':[{'id':c['id'],'etag':note_etag(c['title'],c['body'],c['folder_id'],c['favorite'],c['attachments']),
                                 'meta_etag':digest(c['meta'])} for c in payload['upserts']],
                    'conflicts':[],'missing_blobs':missing,'deleted':[d['id'] for d in payload['deletes']]}
        raise AssertionError(path)
    def transfer(self,method,sha,token,*,data=None,mime='application/octet-stream'):
        if method=='PUT':
            self.blobs[sha],self.types[sha]=data,mime;return {'stored':True,'sha256':sha}
        if sha not in self.blobs:raise HubResponseError(404,'Missing fixture attachment')
        return self.blobs[sha]


class SyncBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory()
        self.directory=Path(self.temp.name)
        self.store=NotesStore(self.directory/'notes.sqlite3')
        self.client=FixtureClient()
        self.session=NotesSession('00000000-0000-0000-0000-000000000001', 'synthetic-notes-token', 'a'*64,'Notes fixture',self.client.origin)
        self.sync=NotesLibrarySync(self.session,self.client,self.directory)
        self.note=self.store.create_note(title='Local edit')
        self.note=self.store.update_note(self.note.id,title='Local edit',body='hello',runs=({'style':'bold','start':0,'end':5},))
    def tearDown(self):
        self.store.close();self.temp.cleanup()
    def remote(self):
        item=payload(self.store,self.note)
        item['etag'],item['meta_etag']=version(item)
        return item
    def test_origin_mismatch_is_rejected_before_using_credentials(self):
        self.client.origin='http://127.0.0.1:3018'
        with self.assertRaises(ConnectError):NotesLibrarySync(self.session,self.client,self.directory)

    def test_cancelled_sync_never_contacts_the_hub(self):
        cancel=threading.Event();cancel.set()
        self.client.request=lambda *args,**kwargs:self.fail('Cancelled sync sent credentials')
        with self.assertRaises(ConnectError):NotesLibrarySync(self.session,self.client,self.directory,cancel=cancel).run()

    def test_plain_text_legacy_page_import_preserves_content(self):
        item=self.remote();item['meta']=None;item['meta_etag']=None
        validated=self.sync._validate_remote(item)
        self.assertEqual(validated['body'],'hello')
        self.assertEqual(validated['meta']['runs'],[])
        self.assertIsNone(validated['meta_etag'])

    def test_legacy_attachment_without_position_is_not_guessed(self):
        item=self.remote();item['meta']=None;item['meta_etag']=None;item['attachments']=['b'*64]
        with self.assertRaises(ConnectError):self.sync._validate_remote(item)

    def test_body_limit_matches_hub_utf16_units(self):
        item=self.remote();item['body']='\u754c'*(256*1024);item['meta']['runs']=[]
        item['etag'],item['meta_etag']=version(item)
        self.assertEqual(self.sync._validate_remote(item)['body'],item['body'])
        item['body']='\U0001f30a'*(128*1024+1)
        item['etag'],item['meta_etag']=version(item)
        with self.assertRaises(ConnectError):self.sync._validate_remote(item)
    def test_unsupported_capability_keeps_local_content(self):
        self.client.cap['notes_meta']=1
        with self.assertRaises(ConnectError):self.sync.run()
        self.assertEqual(self.store.get_note(self.note.id),self.note)
        self.assertIsNone(self.sync._ack(self.store,self.note.id))
    def test_incomplete_library_cannot_remove_or_publish_notes(self):
        self.client.items=[{}]*5000
        with self.assertRaises(ConnectError):self.sync.run()
        self.assertEqual(self.store.get_note(self.note.id),self.note)
    def test_invalid_cloud_metadata_cannot_replace_local_formatting(self):
        remote=self.remote();remote['meta']['runs'][0]['end']=999
        self.client.items=[remote]
        self.client.request=HubFake(self.client).request
        self.assertIn('newer version of Notes',self.sync.run())
        self.assertEqual(self.store.get_note(self.note.id),self.note)
    def test_a_save_between_read_and_apply_wins(self):
        item=self.remote()
        expected=self.sync._fingerprint(item)
        item['title']='Remote change'
        saved=self.store.update_note(self.note.id,title='Newer local edit',body=self.note.body,runs=self.note.runs)
        self.assertFalse(self.sync._write(self.store,item,expected))
        self.assertEqual(self.store.get_note(self.note.id),saved)
        self.assertIsNone(self.sync._ack(self.store,self.note.id))
    def test_missing_attachment_cannot_commit_a_partial_page(self):
        item=self.remote();item['body']='\ufffc';item['attachments']=['b'*64]
        item['meta']['runs']=[{'style':'image','start':0,'end':1,'src':'b'*64+'.png','width':200}]
        item['etag'],item['meta_etag']=version(item)
        def refused(*args,**kwargs):raise HubResponseError(404,'Missing fixture attachment')
        self.sync.blobs.transfer=refused
        from prairie_apps.notes_library_sync import BlobLater
        with self.assertRaises(BlobLater):self.sync._write(self.store,item,self.sync._fingerprint(payload(self.store,self.note)))
        self.assertEqual(self.store.get_note(self.note.id),self.note)
        self.assertIsNone(self.sync._ack(self.store,self.note.id))
    def test_conflict_copy_and_guard_are_kept_once(self):
        item=self.remote();item['title']='Other version'
        expected=self.sync._fingerprint(payload(self.store,self.note))
        guard='fixture-version'
        self.assertTrue(self.sync._write(self.store,item,expected,copy=True,guard=guard))
        self.assertTrue(self.sync._write(self.store,item,expected,copy=True,guard=guard))
        self.assertEqual(len(self.store.list_notes()),2)
        self.assertTrue(self.store.has_kept_version(guard))
        self.assertEqual(self.store.get_note(self.note.id),self.note)


class HandwritingTests(unittest.TestCase):
    """The standalone app carries a page's ink layer like the OS Notes: named by the details only."""
    def setUp(self):
        import gzip,hashlib
        self.temp=TemporaryDirectory()
        self.client=FixtureClient()
        self.hub=HubFake(self.client)
        self.client.request=self.hub.request
        self.session=NotesSession('00000000-0000-0000-0000-000000000001','synthetic-notes-token','a'*64,'Notes fixture',self.client.origin)
        self.blob=gzip.compress(b'{"strokes":[]}')
        self.sha=hashlib.sha256(self.blob).hexdigest()
    def tearDown(self):
        self.temp.cleanup()
    def library(self,name):
        directory=Path(self.temp.name)/name
        directory.mkdir()
        sync=NotesLibrarySync(self.session,self.client,directory)
        sync.blobs=self.hub
        return directory,sync
    def ink_page(self,directory):
        from prairie_apps.notes_ink import store_ink
        self.assertEqual(store_ink(self.blob,directory/'attachments'),self.sha+'.ink')
        store=NotesStore(directory/'notes.sqlite3')
        note=store.create_note(title='Sketch')
        note=store.update_note(note.id,title='Sketch',body='hello',
                               runs=({'start':0,'end':0,'style':'ink','src':self.sha+'.ink','id':'layer-1'},))
        store.close()
        return note
    def test_ink_goes_up_and_comes_down_without_listing_it_in_attachments(self):
        first,sync=self.library('first')
        note=self.ink_page(first)
        self.assertEqual(sync.run(),'Notes synced')
        sent=self.hub.changes[-1]['upserts'][0]
        self.assertEqual(sent['attachments'],[])
        self.assertEqual(self.hub.types[self.sha],'application/vnd.luma.ink+gzip')
        from prairie_apps.notes_sync_metadata import version
        item=dict(sent);item['etag'],item['meta_etag']=version(sent)
        self.client.items=[item]
        second,other=self.library('second')
        self.assertEqual(other.run(),'Notes synced')
        self.assertEqual((second/'attachments'/(self.sha+'.ink')).read_bytes(),self.blob)
        store=NotesStore(second/'notes.sqlite3')
        try:
            self.assertEqual(store.get_note(note.id).runs[0]['src'],self.sha+'.ink')
        finally:
            store.close()
    def test_a_page_whose_ink_is_not_on_the_hub_waits_alone(self):
        first,sync=self.library('first')
        note=self.ink_page(first)
        sync.run()
        from prairie_apps.notes_sync_metadata import payload, version
        sent=self.hub.changes[-1]['upserts'][0]
        item=dict(sent);item['etag'],item['meta_etag']=version(sent)
        plain=dict(item,id='plain-page',title='Plain',body='text',meta=dict(item['meta'],runs=[]))
        plain['etag'],plain['meta_etag']=version(plain)
        self.client.items=[item,plain]
        del self.hub.blobs[self.sha]
        second,other=self.library('second')
        self.assertIn('waiting',other.run())
        store=NotesStore(second/'notes.sqlite3')
        try:
            self.assertEqual(store.get_note('plain-page').body,'text')
            with self.assertRaises(KeyError):store.get_note(note.id)
        finally:
            store.close()
        self.assertNotIn(note.id,[c['id'] for change in self.hub.changes[1:] for c in change['upserts']])
    def test_a_page_this_version_cannot_read_never_stops_the_library(self):
        first,sync=self.library('first')
        self.ink_page(first)
        sync.run()
        from prairie_apps.notes_sync_metadata import version
        sent=self.hub.changes[-1]['upserts'][0]
        future=dict(sent,meta=dict(sent['meta'],runs=[{'start':0,'end':5,'style':'sparkle'}]))
        future['etag'],future['meta_etag']=version(sent)
        plain=dict(sent,id='plain-page',title='Plain',body='text',meta=dict(sent['meta'],runs=[]))
        plain['etag'],plain['meta_etag']=version(plain)
        self.client.items=[future,plain]
        before=len(self.hub.changes)
        self.assertIn('1 cloud page needs a newer version',sync.run())
        store=NotesStore(first/'notes.sqlite3')
        try:
            self.assertEqual(store.get_note('plain-page').body,'text')
            self.assertEqual(store.get_note(sent['id']).runs[0]['style'],'ink')
        finally:
            store.close()
        self.assertNotIn(sent['id'],[c['id'] for change in self.hub.changes[before:] for c in change['upserts']])


class DeletionTests(unittest.TestCase):
    """Two devices with the app and the client it ships with, and the Hub of connect_notes_deletions_unit."""
    def setUp(self):
        from connect_notes_deletions_unit import HttpHub,Hub
        self.temp=TemporaryDirectory()
        self.hub=Hub(refuses=True)
        self.server=HttpHub(self.answer,self.answer)
        self.stores={}
        self.syncs={name:self.device(name,number) for number,name in enumerate('ab',1)}
    def tearDown(self):
        for store in self.stores.values():store.close()
        self.server.close()
        self.temp.cleanup()
    def device(self,name,number):
        directory=Path(self.temp.name)/name
        directory.mkdir()
        self.stores[name]=NotesStore(directory/'notes.sqlite3')
        client=NotesHubClient(self.server.address)
        session=NotesSession(f'00000000-0000-0000-0000-00000000000{number}','synthetic-notes-token','a'*64,'Notes fixture',client.origin)
        return NotesLibrarySync(session,client,directory)
    def answer(self,path,payload=None):
        from prairie_apps.notes_sync_metadata import digest
        url=path
        if path.endswith('/capabilities'):return {'notes_delta':1,'notes_meta':2,'notes_files':1,'notes_layout':2,'notes_deletions':1}
        if payload is None:
            reply=self.hub.get_json(url)
            if '/sync/notes' in path:
                reply['items']=[item if item.get('deleted') else dict(item,meta_etag=digest(item['meta'])) for item in reply['items']]
            return reply
        reply=self.hub.post_json(url,payload)
        for row in reply.get('accepted',[]):row['meta_etag']=digest(self.hub.rows[row['id']]['meta'])
        return reply
    def round(self,names='abab'):
        for name in names:self.assertEqual(self.syncs[name].run(),'Notes synced')
    def live(self,name):return {note.id for note in self.stores[name].list_notes()}
    def test_deleted_on_one_is_deleted_on_the_other_with_what_was_written_there(self):
        from prairie_apps.connect_notes_deletions import deletion_notice
        a,b=self.stores['a'],self.stores['b']
        ids=[a.create_note(title=f'Page {index}',body='text').id for index in range(30)]
        self.round()
        for note_id in ids[:28]:a.soft_delete_note(note_id)
        self.round('a')
        b.update_note(ids[0],title='Page 0',body='text and more')
        b.set_mark('note',ids[1],{'kind':'dot','hue':220})
        self.round('ba')
        for name in 'ab':self.assertEqual(self.live(name),set(ids[28:]),name)
        self.assertEqual(b.get_note(ids[0]).body,'text and more')
        self.assertEqual(deletion_notice(b)[0],'28 pages were deleted on another device. Your changes are in Recently Deleted.')
        b.restore_note(ids[0])
        self.round('ba')
        for name in 'ab':self.assertEqual(self.live(name),{ids[0],*ids[28:]},name)
        self.assertEqual(a.get_note(ids[0]).body,'text and more')
    def test_nothing_to_do_writes_nothing(self):
        folder=self.stores['a'].create_folder('place').id
        self.stores['a'].create_note(title='Page',body='text',folder_id=folder)
        self.stores['a'].soft_delete_note(self.stores['a'].create_note(title='Page',body='text').id)
        self.round('abab')
        seen=lambda:[store.connection.execute('PRAGMA data_version').fetchone()[0] for store in self.stores.values()]
        before=seen()
        self.round('abab')
        self.assertEqual(seen(),before)
    def test_undone_after_the_answer_to_the_deletion_was_lost(self):
        a,b=self.stores['a'],self.stores['b']
        for reached in (True,False):
            page=a.create_note(title='Page',body='text').id
            self.round()
            a.soft_delete_note(page)
            if reached:self.hub.lose_answer=True
            else:self.hub.fail={'notes/changes':ConnectError('no way out')}
            with self.assertRaises(ConnectError):self.syncs['a'].run()
            self.hub.fail={}
            a.restore_note(page)
            self.round()
            self.assertIn(page,self.live('a')&self.live('b'),reached)
            b.soft_delete_note(page)
            self.round('baba')
            self.assertNotIn(page,self.live('a')|self.live('b'),reached)
    def test_a_page_only_moved_here_takes_the_newer_text(self):
        a,b=self.stores['a'],self.stores['b']
        moved,marked=(a.create_note(title=f'Page {index}',body='text').id for index in range(2))
        self.round()
        folder=b.create_folder('place').id
        b.move_note(moved,folder)
        b.set_mark('note',marked,{'kind':'dot','hue':220})
        for note_id in (moved,marked):a.update_note(note_id,title='Page',body='newer')
        self.round('aba')
        for name in 'ab':
            store=self.stores[name]
            self.assertEqual({note.id:note.body for note in store.list_notes()},{moved:'newer',marked:'newer'},name)
            self.assertEqual(store.get_note(moved).folder_id,folder,name)
            self.assertEqual(store.get_mark('note',marked),{'kind':'dot','hue':220},name)
        sent=len(self.hub.sent)
        self.round()
        self.assertEqual(len(self.hub.sent),sent)
    def test_a_page_inside_one_that_moved_away_does_not_stop_the_sync(self):
        a,b=self.stores['a'],self.stores['b']
        parent,child=(a.create_note(title=f'Page {index}',body='text').id for index in range(2))
        self.round()
        a.move_note(child,None,parent_id=parent)
        b.move_note(parent,b.create_folder('place').id)
        self.round('abab')
        for name in 'ab':self.assertEqual(self.live(name),{parent,child},name)
        self.assertEqual(a.get_note(parent).folder_id,b.get_note(parent).folder_id)
        self.assertEqual(a.parent_of(child),b.parent_of(child))
    def test_the_client_takes_the_one_question_with_a_query(self):
        client=NotesHubClient(self.server.address)
        self.assertEqual(client.request('GET','/api/hub/sync/notes?since=0',token='t')['items'],[])
        for method,path in (('GET','notes?since=-1'),('GET','notes?since='),('GET','notes?since=1&x=2'),('GET','notes?since=1#x'),
                            ('GET','notes?since=1\n'),('GET','notes?since=\u0661'),('GET','notes?x=1'),('GET','events?since=1'),('POST','notes?since=1')):
            with self.subTest(path=path),self.assertRaisesRegex(ConnectError,'Unsupported'):
                client.request(method,'/api/hub/sync/'+path,token='t')
    def test_a_page_brought_back_elsewhere_is_not_deleted_by_one_that_was_stopped(self):
        a,b=self.stores['a'],self.stores['b']
        page,other=(a.create_note(title=f'Page {index}',body='text').id for index in range(2))
        self.round()
        rows=b.connection.execute("SELECT key,value FROM metadata WHERE key LIKE 'cloud-ack:%'").fetchall()
        a.soft_delete_note(page)
        self.round('ab')
        with b.connection:     # It ended before its acknowledgements were written.
            b.connection.executemany('INSERT OR REPLACE INTO metadata(key,value) VALUES(?,?)',rows)
        a.restore_note(page)
        self.round('ab')
        for name in 'ab':self.assertEqual(self.live(name),{page,other},name)
    def test_pages_the_hub_lost_go_up_again(self):
        a=self.stores['a']
        ids={a.create_note(title=f'Page {index}',body='text').id for index in range(4)}
        self.round()
        self.hub.rows.clear()
        self.round('ba')
        self.assertEqual((self.live('a'),self.live('b'),self.hub.live()),(ids,ids,ids))
    def test_while_the_hub_cannot_answer_new_pages_still_go_up(self):
        a,b=self.stores['a'],self.stores['b']
        page,other=(a.create_note(title=f'Page {index}',body='text').id for index in range(2))
        self.round()
        a.soft_delete_note(page)
        self.round('a')
        new=b.create_note(title='New',body='written here').id
        self.hub.fail['?since=']=HubResponseError(503,'busy')
        self.assertEqual(self.syncs['b'].run(),'Notes synced. Some pages are waiting for an answer from Luma Hub.')
        self.assertEqual((self.live('b'),self.hub.live()),({page,other,new},{other,new}))
        self.hub.fail.clear()
        self.round('ba')
        self.assertEqual(self.live('b'),{other,new})
    def test_deleted_here_comes_back_for_other_text_only(self):
        a,b=self.stores['a'],self.stores['b']
        ids=[a.create_note(title=f'Page {index}',body='text').id for index in range(4)]
        self.round()
        b.update_note(ids[0],title='Page 0',body='from b')
        b.set_mark('note',ids[1],{'kind':'dot','hue':220})
        b.move_note(ids[2],b.create_folder('Trips').id)
        self.round('b')
        for note_id in ids[:3]:a.soft_delete_note(note_id)
        self.round('abab')
        for name in 'ab':self.assertEqual(self.live(name),{ids[0],ids[3]},name)
        self.assertEqual(a.get_note(ids[0]).body,'from b')
        self.assertEqual(len(a.list_notes(deleted=True)),2,'and no other copy')

    def sign_in_anew(self,name):
        from uuid import uuid4
        old=self.syncs[name]
        session=NotesSession(str(uuid4()),'synthetic-notes-token','a'*64,'Notes fixture',old.session.hub)
        self.syncs[name]=NotesLibrarySync(session,NotesHubClient(self.server.address),old.directory)
    def restored_on_b(self):
        a,b=self.stores['a'],self.stores['b']
        page,other=(a.create_note(title=f'Page {index}',body='text').id for index in range(2))
        self.round()
        self.hub.revision+=500                          # an account with some history
        a.soft_delete_note(page);self.round();b.restore_note(page)
        return page,other
    def test_restored_then_signed_in_anew_before_it_was_sent(self):
        page,other=self.restored_on_b()
        self.sign_in_anew('b');self.round('baba')
        self.assertEqual((self.live('a'),self.live('b')),({page,other},)*2)
        self.stores['a'].soft_delete_note(page);self.round()
        self.assertEqual((self.live('a'),self.live('b')),({other},)*2)
    def test_a_deletion_counts_after_the_host_started_over(self):
        for anew in (False,True):
            with self.subTest(signed_in_anew=anew):
                page,other=self.restored_on_b();self.round('baba')
                self.hub.rows.clear();self.hub.revision=0   # its revisions start from 1 again
                if anew:self.sign_in_anew('a');self.sign_in_anew('b')
                self.round()
                self.assertLessEqual({page,other},self.hub.live())
                self.stores['a'].soft_delete_note(page);self.round()
                self.assertNotIn(page,self.live('a')|self.live('b'))
                self.assertEqual(self.live('a'),self.live('b'))


if __name__=='__main__':unittest.main()
