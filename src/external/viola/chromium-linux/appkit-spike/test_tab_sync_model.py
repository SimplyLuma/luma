# SPDX-License-Identifier: GPL-3.0-only
import copy
import json
import random
import unittest

from tab_sync_model import Model, between, extract, GONE_DAYS


def organization(spaces=None, favorites=()):
    spaces = spaces or {'personal': []}
    return {
        'type': 'viola-browser-organization', 'version': 1, 'activeSpaceId': next(iter(spaces)),
        'settings': {'sidebarWidth': 252}, 'bookmarks': [],
        'profiles': [{'id': 'personal', 'name': 'Personal', 'disabledExtensions': [],
                      'favorites': [tab(t) for t in favorites]}],
        'spaces': [{'id': sid, 'name': sid.title(), 'icon': '🌊', 'theme': 'aurora', 'profileId': 'personal',
                    'pinned': [], 'today': [tab(t) for t in tabs], 'tabGroups': [], 'split': None,
                    'splitTitle': None, 'splitKeepExpanded': False,
                    'tabSort': {'criterion': 'recent-desc', 'keep': False},
                    'activeTabId': tabs[0] if tabs else None, 'syncRemovedTabIds': []}
                   for sid, tabs in spaces.items()],
    }


def tab(identity, url=None):
    return {'id': identity, 'url': url or f'https://example.com/{identity}', 'title': identity, 'favicon': None,
            'createdAt': 1.0, 'lastAccessed': 2.0, 'keepActive': False, 'miniPlayerExcluded': False,
            'muted': False, 'openerTabId': None}


class Device:
    """One browser: its engine organization and its model, wired like tab_sync.py."""
    def __init__(self, name, org, clock):
        self.org = org
        self.model = Model(name, now=clock)
        self.outbox = []
        self.sent = []

    def edit(self, change):
        change(self.org)
        self.sync_local()

    def sync_local(self):
        changed = self.model.local_update(self.org)
        if changed:
            self.outbox.append(json.loads(json.dumps(self.model.delta(changed))))
        self.apply()

    def receive(self, delta):
        if self.model.merge(delta):
            self.apply()

    def apply(self):
        projected = self.model.project(self.org)
        # The engine closes pages named in a workspace's removal list and keeps the rest as given.
        self.org = json.loads(json.dumps(projected))
        self.model.applied(self.org)

    def section(self, space='personal', section='today'):
        space = next(s for s in self.org['spaces'] if s['id'] == space)
        return [t['id'] for t in space[section]]

    def favorites(self):
        return [t['id'] for t in self.org['profiles'][0]['favorites']]


def exchange(*devices):
    moved = True
    while moved:
        moved = False
        for device in devices:
            while device.outbox:
                delta = device.outbox.pop(0)
                device.sent.append(delta)
                moved = True
                for other in devices:
                    if other is not device:
                        other.receive(delta)


def space_of(org, sid):
    return next(s for s in org['spaces'] if s['id'] == sid)


class Clock:
    def __init__(self):
        self.t = 1_800_000_000_000

    def __call__(self):
        self.t += 7
        return self.t


class TabSyncModelTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.a = Device('a', organization({'personal': ['a1', 'a2', 'a3']}), self.clock)
        self.b = Device('b', organization({'personal': ['b1']}), self.clock)
        self.a.sync_local()
        self.b.sync_local()
        exchange(self.a, self.b)

    def assertConverged(self):
        self.assertEqual(extract(self.a.org)['seq'], extract(self.b.org)['seq'])
        self.assertEqual(extract(self.a.org)['t'], extract(self.b.org)['t'])

    def test_first_join_is_the_union_and_converges(self):
        self.assertEqual(sorted(self.a.section()), ['a1', 'a2', 'a3', 'b1'])
        self.assertConverged()

    def test_open_close_navigate_reorder_reach_the_other_device(self):
        def open_tab(org):
            space_of(org, 'personal')['today'].insert(1, tab('a4'))
        self.a.edit(open_tab)
        exchange(self.a, self.b)
        self.assertIn('a4', self.b.section())
        self.assertConverged()

        def close(org):
            space = space_of(org, 'personal')
            space['today'] = [t for t in space['today'] if t['id'] != 'a2']
            space['syncRemovedTabIds'].append('a2')
        self.b.edit(close)
        exchange(self.a, self.b)
        self.assertNotIn('a2', self.a.section())
        self.assertIn('a2', space_of(self.a.org, 'personal')['syncRemovedTabIds'])

        def navigate(org):
            space_of(org, 'personal')['today'][0]['url'] = 'https://luma.example/next'
        self.a.edit(navigate)
        exchange(self.a, self.b)
        first = self.a.section()[0]
        self.assertEqual(next(t for t in space_of(self.b.org, 'personal')['today'] if t['id'] == first)['url'],
                         'https://luma.example/next')

        def reverse(org):
            space_of(org, 'personal')['today'].reverse()
        before = self.b.section()
        self.b.edit(reverse)
        exchange(self.a, self.b)
        self.assertEqual(self.a.section(), list(reversed(before)))
        self.assertConverged()

    def test_a_move_changes_one_key(self):
        def move_last_first(org):
            today = space_of(org, 'personal')['today']
            today.insert(0, today.pop())
        self.a.edit(move_last_first)
        self.assertEqual(len(self.a.outbox[-1]['t']), 1)

    def test_pin_to_favorites_syncs(self):
        def pin(org):
            space = space_of(org, 'personal')
            moved = next(t for t in space['today'] if t['id'] == 'a1')
            space['today'].remove(moved)
            org['profiles'][0]['favorites'].append(moved)
        self.a.edit(pin)
        exchange(self.a, self.b)
        self.assertEqual(self.b.favorites(), ['a1'])
        self.assertNotIn('a1', self.b.section())
        self.assertConverged()

    def test_close_wins_over_an_offline_edit(self):
        def close(org):
            space = space_of(org, 'personal')
            space['today'] = [t for t in space['today'] if t['id'] != 'a1']
            space['syncRemovedTabIds'].append('a1')

        def navigate(org):
            next(t for t in space_of(org, 'personal')['today'] if t['id'] == 'a1')['url'] = 'https://later.example/'
        self.a.edit(close)
        self.b.edit(navigate)            # offline: hasn't seen the close, edits afterwards
        exchange(self.a, self.b)
        self.assertNotIn('a1', self.a.section())
        self.assertNotIn('a1', self.b.section())
        self.assertConverged()

    def test_offline_edits_on_both_sides_merge(self):
        self.a.edit(lambda org: space_of(org, 'personal')['today'].append(tab('a9')))
        self.b.edit(lambda org: space_of(org, 'personal')['today'].insert(0, tab('b9')))

        def close_b1(org):
            space = space_of(org, 'personal')
            space['today'] = [t for t in space['today'] if t['id'] != 'b1']
            space['syncRemovedTabIds'].append('b1')
        self.a.edit(close_b1)
        exchange(self.a, self.b)
        self.assertIn('a9', self.b.section())
        self.assertIn('b9', self.a.section())
        self.assertNotIn('b1', self.b.section())
        self.assertConverged()

    def test_reopened_tab_comes_back_everywhere(self):
        def close(org):
            space = space_of(org, 'personal')
            space['today'] = [t for t in space['today'] if t['id'] != 'a3']
            space['syncRemovedTabIds'].append('a3')
        self.a.edit(close)
        exchange(self.a, self.b)

        def reopen(org):
            space = space_of(org, 'personal')
            space['syncRemovedTabIds'].remove('a3')
            space['today'].append(tab('a3'))
        self.a.edit(reopen)
        exchange(self.a, self.b)
        self.assertIn('a3', self.b.section())
        self.assertNotIn('a3', space_of(self.b.org, 'personal')['syncRemovedTabIds'])

    def test_a_wiped_profile_takes_the_account_tabs_back(self):
        self.b.org = organization({'personal': ['fresh']})
        self.b.sync_local()
        exchange(self.a, self.b)
        self.assertEqual(sorted(self.a.section()), ['a1', 'a2', 'a3', 'b1', 'fresh'])
        self.assertEqual(sorted(self.b.section()), ['a1', 'a2', 'a3', 'b1', 'fresh'])

    def test_unexplained_disappearance_is_not_a_close(self):
        def lose(org):
            space = space_of(org, 'personal')
            space['today'] = [t for t in space['today'] if t['id'] != 'a2']
        self.a.edit(lose)
        exchange(self.a, self.b)
        self.assertIn('a2', self.b.section())
        self.assertIn('a2', self.a.section())          # put back from the account

    def test_workspaces_sync_and_deleting_one_closes_its_tabs(self):
        def add_space(org):
            space = copy.deepcopy(space_of(org, 'personal'))
            space.update(id='work', name='Work', today=[tab('w1'), tab('w2')], syncRemovedTabIds=[])
            org['spaces'].append(space)
        self.a.edit(add_space)
        exchange(self.a, self.b)
        self.assertEqual(self.b.section('work'), ['w1', 'w2'])

        def rename(org):
            space_of(org, 'work')['name'] = 'Office'
        self.b.edit(rename)
        exchange(self.a, self.b)
        self.assertEqual(space_of(self.a.org, 'work')['name'], 'Office')

        def delete(org):
            org['spaces'] = [s for s in org['spaces'] if s['id'] != 'work']
        self.a.edit(delete)
        exchange(self.a, self.b)
        self.assertEqual([s['id'] for s in self.b.org['spaces']], ['personal'])
        self.assertNotIn('w1', self.b.section())
        self.assertConverged()

    def test_device_layout_stays_local(self):
        def local_only(org):
            org['settings']['sidebarWidth'] = 400
            space = space_of(org, 'personal')
            space['activeTabId'] = 'a3'
            space['split'] = {'t': 'leaf'}
            space['today'][0]['lastAccessed'] = 99.0
        self.a.edit(local_only)
        self.assertEqual(self.a.outbox, [])
        exchange(self.a, self.b)
        self.assertEqual(self.b.org['settings']['sidebarWidth'], 252)

    def test_merge_is_order_free_and_idempotent(self):
        rng = random.Random(7)
        for step in range(30):
            device = rng.choice((self.a, self.b))
            ids = device.section()
            op = rng.choice(('open', 'close', 'move', 'nav'))

            def change(org, op=op, ids=ids, step=step):
                space = space_of(org, 'personal')
                if op == 'open' or not ids:
                    space['today'].insert(rng.randrange(len(space['today']) + 1), tab(f'r{step}'))
                elif op == 'close':
                    victim = rng.choice(ids)
                    space['today'] = [t for t in space['today'] if t['id'] != victim]
                    space['syncRemovedTabIds'].append(victim)
                elif op == 'move':
                    today = space['today']
                    today.insert(rng.randrange(len(today)), today.pop(rng.randrange(len(today))))
                else:
                    rng.choice(space['today'])['url'] = f'https://n.example/{step}'
            device.edit(change)
            exchange(self.a, self.b)
        self.assertConverged()
        late = Model('c', now=self.clock)
        deltas = self.a.sent + self.b.sent
        shuffled = deltas[:] + deltas[:]
        rng.shuffle(shuffled)
        for delta in shuffled:
            late.merge(delta)
        self.assertEqual(late.state, self.a.model.state)
        self.assertEqual(self.a.model.state, self.b.model.state)

    def test_closed_entries_are_forgotten_after_a_while(self):
        def close(org):
            space = space_of(org, 'personal')
            space['today'] = [t for t in space['today'] if t['id'] != 'a1']
            space['syncRemovedTabIds'].append('a1')
        self.a.edit(close)
        self.assertIn('a1', self.a.model.state['t'])
        self.clock.t += (GONE_DAYS + 1) * 86400 * 1000
        self.assertEqual(self.a.model.gc(), 1)
        self.assertNotIn('a1', self.a.model.state['t'])

    def test_loading_titles_stay_home(self):
        def loading(org):
            t = space_of(org, 'personal')['today'][0]
            t['url'] = 'https://luma.example/page'
            t['title'] = 'luma.example/page'
        self.a.edit(loading)
        sent = self.a.outbox[-1]['t']
        self.assertEqual(len(sent), 1)
        entry = next(iter(sent.values()))
        self.assertIn('url', entry)
        self.assertNotEqual(entry['title'][0], 'luma.example/page')

        def loaded(org):
            space_of(org, 'personal')['today'][0]['title'] = 'Luma'
        self.a.edit(loaded)
        self.assertEqual(next(iter(self.a.outbox[-1]['t'].values()))['title'][0], 'Luma')

    def test_local_pages_stay_local(self):
        self.a.edit(lambda org: space_of(org, 'personal')['today'].append(tab('f1', 'file:///home/me/secret.html')))
        self.assertEqual(self.a.outbox, [])
        exchange(self.a, self.b)
        self.assertNotIn('f1', self.b.section())
        self.assertIn('f1', self.a.section())          # kept here by the projection

        def middle(org):
            today = space_of(org, 'personal')['today']
            local = next(t for t in today if t['id'] == 'f1')
            today.remove(local)
            today.insert(1, local)
        self.a.edit(middle)
        place = self.a.section().index('f1')
        self.b.edit(lambda org: space_of(org, 'personal')['today'].append(tab('b2')))
        exchange(self.a, self.b)
        self.assertEqual(self.a.section().index('f1'), place)      # a remote change doesn't move it

    def test_between(self):
        keys = [between(None, None)]
        for _ in range(200):
            keys.append(between(keys[-1], None))
            keys.insert(0, between(None, keys[0]))
            i = len(keys) // 2
            keys.insert(i, between(keys[i - 1], keys[i]))
        self.assertEqual(keys, sorted(keys))
        self.assertEqual(len(set(keys)), len(keys))
        self.assertTrue(all(not k.endswith('0') for k in keys))

    def test_bad_input_is_ignored(self):
        self.assertEqual(self.a.model.merge({'t': {'x': {'url': 'not a register'}}}), set())
        self.assertEqual(self.a.model.merge({'t': {'x': {'nope': ['v', [1, 1, 'd']]}}}), set())
        self.a.model.merge({'t': {'x': {'url': [42, [9e15, 0, 'evil']], 'alive': [True, [9e15, 0, 'evil']],
                                        'home': ['s:personal', [9e15, 0, 'evil']]}}})
        projected = self.a.model.project(self.a.org)
        url = next(t for t in space_of(projected, 'personal')['today'] if t['id'] == 'x')['url']
        self.assertEqual(url, 'about:blank')


if __name__ == '__main__':
    unittest.main()
