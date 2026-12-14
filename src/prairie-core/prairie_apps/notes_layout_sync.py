# SPDX-License-Identifier: Apache-2.0
"""Folder and sidebar synchronization with versioned whole-layout publication.

The account's sidebar order names the pages and folders the account has. What stays on this device only (a page
from another account's time, a folder deleted elsewhere that still holds pages) keeps its place here and is never
named there. An entry there for a page that is not here yet is kept, after the entry it follows. The order is
published when something of the account's is missing from it or was moved here; an entry too many is no reason,
and goes with the next change, so two devices that don't have the same pages never answer each other.

A folder the person deleted here stays deleted: one that comes back empty, because another device wrote to it
meanwhile or still had it, is deleted again. One with a page in it comes back with the page.
"""
from copy import deepcopy
import json

from .connect_sync import ConnectError
from .notes_backend import FOLDER_KEY, _validate_mark
from .notes_sync_metadata import digest, encoded, identifier


# The fields this version reads. A newer device's extra fields are kept as the
# account has them and sent back unchanged, never stripped (connect_collections).
FIELDS = {'root': ('kind','id','order'), 'folder': ('kind','id','name','parent','mark','order','favorite')}


def _known_fields(item):
    return {key:item[key] for key in FIELDS[item['kind']] if key in item}


def _sound(items,before=None):
    """A tree: two devices that move folders, or delete one, at the same time can leave a folder in one that is
    gone, or two inside each other. Such a folder goes to the top level. Of two inside each other the one that
    was there ``before`` goes, else the one with the lower id: a device that sends its move again keeps it."""
    before = before or {}
    folders = {key:item for key,item in items.items() if item['kind']=='folder'}
    parents = {key:item['parent'] if item['parent'] in folders else None for key,item in folders.items()}
    for key in sorted(parents):
        path = [key]
        while (above := parents[path[-1]]) is not None and above not in path:
            path.append(above)
        if above is not None:
            ring = path[path.index(above):]
            parents[min(ring,key=lambda each:(before.get(each,{}).get('parent')!=parents[each],each))] = None
    return {key:{**item,'parent':parents[key]} if key in folders else item for key,item in items.items()}


def _merged(here,there,before):
    """What was changed here on what was changed there; the account's where both changed the same."""
    return {**there,**{key:value for key,value in here.items() if there[key]==before.get(key,there[key])}}


def _in_order(mine, theirs):
    """What both have stands in the same order in both."""
    common = set(mine)&set(theirs)
    return [entry for entry in mine if entry in common]==[entry for entry in theirs if entry in common]


def _weave(order, others):
    """``order`` with the entries only ``others`` has, each after the one it follows there."""
    present = set(order)
    if not present.intersection(others):
        return [*order,*others]
    after,anchor = {},None
    for entry in others:
        if entry in present:
            anchor = entry
        else:
            after.setdefault(anchor,[]).append(entry)
    return [*after.get(None,()),*(entry for key in order for entry in (key,*after.get(key,())))]


class NotesLayoutSync:
    def __init__(self, request):
        self.request = request

    @staticmethod
    def snapshot(store):
        parents = store.folder_parents()
        result = {folder.id:{'kind':'folder','id':folder.id,'name':folder.name,
                  'parent':parents.get(folder.id),'mark':store.get_mark('folder',folder.id),
                  'order':folder.sort_order,'favorite':bool(folder.favorite)}
                  for folder in store.list_folders()}
        result['root'] = {'kind':'root','id':'root','order':[store.root_key(item) for item in store.root_items()]}
        return result

    @staticmethod
    def validate(items,before=None):
        if not isinstance(items,list) or len(items)>1000:
            raise ConnectError('The cloud folder list could not be read.')
        result = {}
        try:
            for row in items:
                item = row['data']
                if not isinstance(item,dict) or len(encoded(item))>64*1024:
                    raise ValueError()
                key = identifier(item['id'])
                if key in result or row['uid'] != key:
                    raise ValueError()
                if item['kind']=='root':
                    if key!='root' or not set(FIELDS['root'])<=set(item) or not isinstance(item['order'],list) or len(item['order'])>10000:
                        raise ValueError()
                    for entry in item['order']:
                        if not isinstance(entry,str):
                            raise ValueError()
                        kind,separator,subject = entry.partition(':')
                        if kind not in ('note','folder') or not separator:
                            raise ValueError()
                        identifier(subject)
                    if len(set(item['order']))!=len(item['order']):
                        raise ValueError()
                elif item['kind']=='folder':
                    if (not set(FIELDS['folder'])<=set(item)
                            or not isinstance(item['name'],str) or not item['name'].strip() or len(item['name'])>240
                            or type(item['order']) is not int or abs(item['order'])>2**53-1
                            or type(item['favorite']) is not bool):
                        raise ValueError()
                    identifier(item['parent'],optional=True)
                    if item['mark'] is not None and not isinstance(item['mark'],dict):
                        raise ValueError()
                    _validate_mark(item['mark'])
                else:
                    raise ValueError()
                result[key] = deepcopy(item)
        except (KeyError,TypeError,ValueError):
            raise ConnectError('The cloud folder layout is invalid. Local folders are unchanged.') from None
        return _sound(result,before)

    @staticmethod
    def _apart(store,pages):
        """Folders that were here when this account came back and not in its layout: they may be another
        account's. One that holds a page the account has is the account's."""
        row = store.connection.execute("SELECT value FROM metadata WHERE key='cloud-layout-apart'").fetchone()
        apart,parents = set(json.loads(row[0]) if row else ()),store.folder_parents()
        for note in store.list_notes():
            folder = note.folder_id if pages is None or note.id in pages[0] else None
            while folder in apart:
                apart.discard(folder);folder = parents.get(folder)
        return apart

    @staticmethod
    def _shared_order(here,there,withheld,pages):
        """This device's sidebar order without what stays here, and whether the account's says anything else."""
        has,unsure = pages if pages is not None else (None,set())
        listed = set(there or ())
        def shared(entry):
            kind,_,subject = entry.partition(':')
            if kind=='folder':
                return subject not in withheld
            return has is None or subject in has or subject in unsure and entry in listed
        mine = [entry for entry in here if shared(entry)]
        return mine,there is None or not listed.issuperset(mine) or not _in_order(mine,there)

    @staticmethod
    def _with_theirs(store,mine,there,pages):
        """That order with the account's entries for pages this device doesn't have yet."""
        unsure = pages[1] if pages is not None else ()
        # Not at the top level any more, deleted, or only here.
        gone = {note.id for deleted in (False,True) for note in store.list_notes(deleted=deleted)}
        gone = {'note:'+note_id for note_id in gone.union(store.account_deletions()).difference(unsure)}
        present = set(mine)
        return _weave(mine,[entry for entry in there or () if entry in present or entry.startswith('note:') and entry not in gone])

    def run(self,store,*,publish=True,account_wins=False,pages=None):
        """``account_wins``: folders were arranged here while another account was signed in. The account's
        arrangement is taken, nothing is published, and a folder only this device has stays here while it
        holds pages (an empty one goes on the next run).
        ``pages``: (ids of the pages the account has, ids of those it can't be said of now); every other page stays
        here only. Without it all of them are the account's."""
        reply = self.request('GET','collections/notes-layout')
        row = store.connection.execute("SELECT value FROM metadata WHERE key='cloud-layout'").fetchone()
        known = json.loads(row[0]) if row else {}
        account = self.validate(reply.get('items'),known)
        remote = {key:_known_fields(item) for key,item in account.items()}
        listed = {row['uid']:_known_fields(row['data']) for row in reply['items']}      # as the Hub has it
        if type(reply.get('revision')) is not int or reply['revision']<0:
            raise ConnectError('The cloud folder revision could not be read.')
        if 'root' not in remote:
            # Every published layout has its root order. A list without one was never published, or was
            # reset: nothing in it says a folder was deleted, and this device's folders go up again.
            known = {}
        local,noted = self.snapshot(store),store.folder_notes()
        deleted = {key for key,what in noted.items() if what=='deleted'}
        restored = {key for key,what in noted.items() if what=='back' and key in local}
        # Not this device's to publish: the device that made it does, or it was deleted since.
        came = {key for key,what in noted.items() if what!='back' and 'root' in remote}
        apart = self._apart(store,pages) if 'root' not in remote and not account_wins else set()
        incoming = {}
        for key,item in remote.items():
            if item['kind']=='root':
                # A preference: an order changed on both sides stays as it is here, and is published.
                here = local['root']['order']
                if not _in_order(here,item['order']) and (account_wins or _in_order(here,known.get('root',{}).get('order',()))):
                    incoming[key] = {**item,'order':_weave(item['order'],here)}
                continue
            if local.get(key)==item:
                continue
            if account_wins:
                incoming[key] = item
                continue
            if key not in local:
                # Removed here since the last exchange: publish the delete
                # instead of taking the folder back from the account, also
                # when its name, icon or place changed there meanwhile.
                if key in known or key in deleted:
                    continue
                incoming[key] = item
            elif local[key]==known.get(key) or key not in known:
                # Unchanged here; or the first layout exchange, or a folder that
                # came with a page just before this: nothing says this device
                # changed anything, so the account's layout is taken as it is.
                incoming[key] = item
            elif item!=known[key]:
                incoming[key] = _merged(local[key],item,known[key])
        incoming.update((key,item) for key,item in _sound({**local,**incoming},known).items() if item!={**local,**incoming}[key])
        # What this device and the account have in common, kept before anything else can fail: a pass that
        # stops must not make an exchanged folder look like a new one.
        common = {**known,**{key:item for key,item in remote.items()
                            if key in incoming or key in local and item['kind']=='folder'}}
        learned = 'root' in remote and not account_wins and common!=known
        if incoming or learned:
            if incoming:
                store._backup_before_v70_write()
            with store.connection:
                if learned:
                    store.connection.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES('cloud-layout',?)",
                                             (json.dumps(common,allow_nan=False),))
                for key,item in incoming.items():
                    if item['kind']=='root':
                        store.connection.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES('sidebar-root-order',?)",
                                                 (json.dumps(item['order']),))
                        continue
                    store.connection.execute('''INSERT INTO folders(id,name,favorite,sort_order,expanded)
                        VALUES(?,?,?,?,1) ON CONFLICT(id) DO UPDATE SET name=excluded.name,favorite=excluded.favorite,sort_order=excluded.sort_order''',
                        (key,item['name'],int(item['favorite']),item['order']))
                    for prefix,value in (('folder-parent:',item['parent']),('mark:folder:',item['mark'])):
                        if value is None:
                            store.connection.execute('DELETE FROM metadata WHERE key=?',(prefix+key,))
                        else:
                            store.connection.execute('INSERT OR REPLACE INTO metadata(key,value) VALUES(?,?)',
                                (prefix+key, json.dumps(value) if prefix=='mark:folder:' else value))
        # A folder this device had exchanged and the account no longer lists was deleted elsewhere: it goes
        # here too, whatever its name, icon, place or favourite is here. Its pages went to Recently Deleted
        # on their own records before this; one still in it was not deleted, and keeps the folder here until
        # it moves or goes. A folder inside it that was not deleted moves to the top level.
        elsewhere = {key for key,item in known.items() if item['kind']=='folder'}|came
        if not row and 'root' in remote:
            # Never exchanged (an older library): a folder whose pages the account deleted was the account's.
            elsewhere |= {note.folder_id for note in store.list_notes(deleted=True)
                          if note.folder_id and note.id in store.account_deletions()}
        for key in sorted(elsewhere.intersection(local).difference(restored)):
            if (key not in remote or key in deleted) and not store.list_notes(folder_id=key):
                store.delete_folder(key,elsewhere=key not in deleted)
        if not publish:
            return
        if account_wins:
            with store.connection:
                # Where the account has no layout, now or after a reset, nothing else tells these from its own.
                store.connection.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES('cloud-layout-apart',?)",
                                         (json.dumps(sorted(key for key in self.snapshot(store) if key!='root' and key not in remote)),))
                store.connection.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES('cloud-layout',?)",(json.dumps(self.snapshot(store),allow_nan=False),))
                # Nor does what was deleted meanwhile say anything of this account's folders.
                store.connection.execute("DELETE FROM metadata WHERE key LIKE ?",(FOLDER_KEY+'%',))
            return
        current = self.snapshot(store)
        # A folder deleted on another device that is kept here (it still holds pages, or changed
        # here) stays on this device only: publishing it would bring it back on every device.
        # Folders inside it stay here too, so the account never names a missing parent.
        # One that was renamed, marked or moved here after that, or got another folder, is the person's
        # again, and is published. So is one deleted here that a page of the account brought back: it is on every
        # device then, and only the account keeps its name, place and icon the same there.
        held = store.connection.execute("SELECT value FROM metadata WHERE key='cloud-layout-held'").fetchone()
        held = json.loads(held[0]) if held else {}
        again = restored|{key for key,item in held.items() if key in current and any(
            current[key][field]!=item[field] for field in ('name','mark','parent','favorite'))}
        again |= deleted.intersection(note.folder_id for note in store.list_notes() if pages is None or note.id in pages[0])
        absent = {key for key,item in current.items() if item['kind']=='folder'
                  and (key not in remote and (key in known or key in came) or key in apart)}
        for key,item in current.items():
            if item['kind']=='folder' and key not in absent and item['parent']!=known.get(key,{}).get('parent'):
                while (key := current[key]['parent']) is not None:
                    again.add(key)
        withheld = absent-(again-apart)
        while grown := {key for key,item in current.items()
                        if item['kind']=='folder' and item['parent'] in withheld} - withheld:
            withheld |= grown
        shown = {key:item for key,item in current.items() if key!='root' and key not in withheld}
        there = remote.get('root',{}).get('order')
        mine,needed = self._shared_order(current['root']['order'],there,withheld,pages)
        # A device that always puts its own order back (an earlier version) is not answered for ever. An order
        # the person changed here since the last exchange is no answer.
        sent = store.connection.execute("SELECT value FROM metadata WHERE key='cloud-layout-sent'").fetchone()
        sent,this = json.loads(sent[0]) if sent else ['',0],digest(mine)
        if needed and there is not None:
            moved = not _in_order(local['root']['order'],known.get('root',{}).get('order',()))
            sent = [this,sent[1]+1 if sent[0]==this and not moved else 1]
            needed = sent[1]<=3
        changes = [{'op':'delete','uid':key} for key in listed if key not in current and (key in known or key in deleted)]
        if needed or changes or any(listed.get(key)!=item for key,item in shown.items()):
            shown['root'] = {**current['root'],'order':self._with_theirs(store,mine,there,pages)}
        changes = [{'op':'upsert','uid':key,'data':{**account.get(key,{}),**item}}
                   for key,item in shown.items() if listed.get(key)!=item]+changes
        if changes:
            result = self.request('POST','collections/notes-layout',{'base_revision':reply['revision'],'changes':changes})
            if result.get('conflict'):
                raise ConnectError('Folders changed on another device during sync. The next sync will merge them.')
            accepted = {key:_known_fields(item) for key,item in self.validate(result.get('items')).items()}
        # What was sent is the account's now; what another device wrote meanwhile is taken on the next pass.
        layout = json.dumps(current,allow_nan=False)
        kept = {key:current[key] for key in withheld-apart}
        done = [FOLDER_KEY+key for key,what in noted.items() if what!='deleted' or key in current]
        if not row or row[0]!=layout or learned or held!=kept or done or needed:     # any write in the library starts the next pass
            with store.connection:
                store.connection.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES('cloud-layout',?)",(layout,))
                store.connection.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES('cloud-layout-held',?)",(json.dumps(kept),))
                store.connection.executemany('DELETE FROM metadata WHERE key=?',[(key,) for key in done])
                if needed and there is not None:
                    store.connection.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES('cloud-layout-sent',?)",(json.dumps(sent),))
        if changes and any(accepted.get(key)!=item for key,item in shown.items()):
            raise ConnectError('The Hub did not confirm the folder layout.')
