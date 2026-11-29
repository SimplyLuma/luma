# SPDX-License-Identifier: GPL-3.0-only
"""The synced shape of the browser's tabs, workspaces and profiles: a state CRDT.

Every synced field of every tab, workspace and profile is a register holding
(value, clock). The clock is a hybrid logical clock [ms, counter, device], so
a later edit wins and two devices that saw the same edits hold the same
state whatever order the edits arrived in, however often. A closed tab keeps
its entry with ``alive`` false: an edit made elsewhere without seeing the
close never brings it back; only reopening it (a newer ``alive`` true) does.
Order is a fractional key per tab within its section, so a move changes one
key and two devices that move different tabs at once both keep their moves.

Only the person's organization is here: url, title and favicon of each tab,
its section and order, and each workspace's name, icon, theme, groups and
sort. Window layout, the active tab, split views, sidebar width, the lens and
every browser setting stay on the device. Private windows have no
organization at all, so nothing of theirs can reach this model.

No GLib and no I/O: tab_sync.py moves states between the engine, the disk and
luma-coeditd.
"""
import copy
import json
import time

VERSION = 1
TAB_FIELDS = ('url', 'title', 'favicon', 'home', 'section', 'order', 'alive')
SPACE_FIELDS = ('name', 'icon', 'theme', 'profileId', 'tabGroups', 'tabSort', 'order', 'alive')
PROFILE_FIELDS = ('name', 'order', 'alive')
KINDS = {'t': TAB_FIELDS, 's': SPACE_FIELDS, 'p': PROFILE_FIELDS}
SECTIONS = ('favorite', 'pinned', 'today')
GONE_DAYS = 14                 # a closed entry is forgotten after this; a device offline longer may bring it back
MAX_GONE = 5000                # closed entries kept at most, newest first
MAX_REMOVED_KEPT = 1000        # the engine's own per-workspace removal list, trimmed to its newest
LIMITS = {'url': 4096, 'title': 512, 'favicon': 2048, 'name': 120, 'icon': 32}
DIGITS = '0123456789abcdefghijklmnopqrstuvwxyz'


def between(low, high):
    """A key strictly between two keys (None = unbounded); keys never end in '0'."""
    result = []
    index = 0
    while True:
        a = DIGITS.index(low[index]) if low and index < len(low) else 0
        b = DIGITS.index(high[index]) if high is not None and index < len(high) else len(DIGITS)
        if a == b:
            result.append(DIGITS[a])
            index += 1
            continue
        if b - a > 1:
            result.append(DIGITS[(a + b) // 2])
            return ''.join(result)
        result.append(DIGITS[a])
        index += 1
        high = None


def _bounded(field, value):
    if isinstance(value, str) and field in LIMITS:
        return value[:LIMITS[field]]
    return value


def syncable_url(url):
    """Web pages travel; a file, data or extension page on this device means nothing (or too much) elsewhere."""
    return url == 'about:blank' or url.startswith(('https://', 'http://'))


def placeholder_title(title, url):
    """The engine shows the address as the title until the page names itself: not worth sending."""
    if not title:
        return True
    bare = url.split('://', 1)[-1]
    return title in (url, bare) or (len(title) >= 8 and bare.startswith(title))


def _clock_key(clock):
    return (int(clock[0]), int(clock[1]), str(clock[2]))


def _newer(left, right):
    """True when register ``left`` should replace ``right`` (deterministic on equal clocks)."""
    if right is None:
        return True
    lk, rk = _clock_key(left[1]), _clock_key(right[1])
    if lk != rk:
        return lk > rk
    return json.dumps(left[0], sort_keys=True) > json.dumps(right[0], sort_keys=True)


def extract(organization):
    """The synced projection of an engine organization (ExportOrganizationForSync)."""
    tabs, spaces, profiles, sequences, removed = {}, {}, {}, {}, set()
    for index, profile in enumerate(organization.get('profiles') or []):
        pid = profile.get('id')
        if not pid:
            continue
        profiles[pid] = {'name': profile.get('name') or 'Profile', 'pos': index}
        home = 'p:' + pid
        sequences[home + '/favorite'] = []
        for tab in profile.get('favorites') or []:
            if tab.get('id') and tab['id'] not in tabs:
                tabs[tab['id']] = _tab_fields(tab, home, 'favorite')
                sequences[home + '/favorite'].append(tab['id'])
    for index, space in enumerate(organization.get('spaces') or []):
        sid = space.get('id')
        if not sid:
            continue
        spaces[sid] = {'name': space.get('name') or 'Workspace', 'icon': space.get('icon') or '',
                       'theme': space.get('theme') or 'aurora', 'profileId': space.get('profileId') or '',
                       'tabGroups': space.get('tabGroups') or [], 'tabSort': space.get('tabSort') or {},
                       'pos': index}
        removed.update(i for i in space.get('syncRemovedTabIds') or [] if isinstance(i, str))
        home = 's:' + sid
        for section in ('pinned', 'today'):
            key = home + '/' + section
            sequences[key] = []
            for tab in space.get(section) or []:
                if tab.get('id') and tab['id'] not in tabs:
                    tabs[tab['id']] = _tab_fields(tab, home, section)
                    sequences[key].append(tab['id'])
    sequences['spaces'] = [s for s in spaces]
    sequences['profiles'] = [p for p in profiles]
    return {'t': tabs, 's': spaces, 'p': profiles, 'seq': sequences, 'removed': sorted(removed)}


def _tab_fields(tab, home, section):
    favicon = tab.get('favicon')
    if not isinstance(favicon, str) or favicon.startswith('data:'):
        favicon = None
    return {'url': _bounded('url', tab.get('url') or 'about:blank'),
            'title': _bounded('title', tab.get('title') or ''),
            'favicon': _bounded('favicon', favicon), 'home': home, 'section': section}


class Model:
    def __init__(self, device, state=None, shadow=None, now=None):
        self.device = str(device)[:40]
        self.now = now or (lambda: time.time() * 1000)
        self.state = {'v': VERSION, 't': {}, 's': {}, 'p': {}}
        self.last = [0, 0, self.device]
        self.shadow = shadow            # the engine's organization as last read or written, extracted
        if state:
            self.merge(state)

    # ------------------------------------------------------------ clocks
    def tick(self):
        wall = int(self.now())
        if wall > self.last[0]:
            self.last = [wall, 0, self.device]
        else:
            self.last = [self.last[0], self.last[1] + 1, self.device]
        return list(self.last)

    def _observe(self, clock):
        if _clock_key(clock)[:2] > tuple(self.last[:2]):
            self.last = [int(clock[0]), int(clock[1]), self.device]

    # ------------------------------------------------------------ registers
    def get(self, kind, key, field, default=None):
        register = self.state[kind].get(key, {}).get(field)
        return default if register is None else register[0]

    def alive(self, kind, key):
        return bool(self.get(kind, key, 'alive', False))

    def _set(self, kind, key, field, value, clock, changed):
        entry = self.state[kind].setdefault(key, {})
        register = [_bounded(field, value), clock]
        if _newer(register, entry.get(field)):
            entry[field] = register
            changed.add((kind, key))

    def merge(self, remote):
        """Fold a state or a delta in; returns the (kind, key) entries that changed."""
        changed = set()
        if not isinstance(remote, dict):
            return changed
        for kind, fields in KINDS.items():
            for key, entry in (remote.get(kind) or {}).items():
                if not isinstance(key, str) or not isinstance(entry, dict) or len(key) > 160:
                    continue
                for field, register in entry.items():
                    if (field not in fields or not isinstance(register, list) or len(register) != 2
                            or not isinstance(register[1], list) or len(register[1]) != 3):
                        continue
                    try:
                        clock = [int(register[1][0]), int(register[1][1]), str(register[1][2])[:40]]
                    except (TypeError, ValueError):
                        continue
                    self._observe(clock)
                    self._set(kind, key, field, register[0], clock, changed)
        return changed

    def delta(self, entries):
        """The listed entries as a partial state, for the live channel."""
        out = {'v': VERSION}
        for kind, key in entries:
            entry = self.state[kind].get(key)
            if entry:
                out.setdefault(kind, {})[key] = copy.deepcopy(entry)
        return out

    def gc(self):
        """Forget closed entries older than GONE_DAYS, and the oldest beyond MAX_GONE."""
        horizon = self.now() - GONE_DAYS * 86400 * 1000
        dropped = 0
        for kind in KINDS:
            gone = [(entry['alive'][1][0], key) for key, entry in self.state[kind].items()
                    if 'alive' in entry and not entry['alive'][0]]
            gone.sort(reverse=True)
            for index, (at, key) in enumerate(gone):
                if at < horizon or index >= MAX_GONE:
                    del self.state[kind][key]
                    dropped += 1
        return dropped

    # ------------------------------------------------------------ the engine's organization
    def local_update(self, organization):
        """Record what the person changed in this browser since the last read; returns changed entries.

        Changes are what differs from the shadow (the organization as this model last saw or wrote it),
        so a remote edit that hasn't reached the engine yet is never mistaken for a local one.
        """
        current = extract(organization)
        shadow = self.shadow or {'t': {}, 's': {}, 'p': {}, 'seq': {}, 'removed': []}
        changed = set()
        known = set(shadow['t'])
        # A wiped or replaced profile shows none of the tabs it had, and closed none of them: never read
        # that as "closed everything". The next apply puts the account's tabs back.
        wiped = bool(known) and not (known & set(current['t'])) and not (known & set(current['removed']))
        clock = None

        def stamp():
            nonlocal clock
            clock = clock or self.tick()
            return clock

        for kind, fields in (('p', ('name',)), ('s', ('name', 'icon', 'theme', 'profileId', 'tabGroups', 'tabSort')),
                             ('t', ('url', 'title', 'favicon', 'home', 'section'))):
            for key, values in current[kind].items():
                before = shadow[kind].get(key)
                exists = key in self.state[kind]
                if kind == 't' and not syncable_url(values['url']):
                    continue        # stays on this device; a synced tab keeps its last web address elsewhere
                if not exists or (not self.alive(kind, key) and before is None):
                    # New here, or reopened here (a closed tab restored with its identity).
                    for field in fields:
                        self._set(kind, key, field, values[field], stamp(), changed)
                    self._set(kind, key, 'alive', True, stamp(), changed)
                    continue
                if before is None:
                    continue        # known to the account but not yet applied here: the account's values stand
                for field in fields:
                    if values[field] != before.get(field):
                        if kind == 't' and field == 'title' and placeholder_title(values['title'], values['url']):
                            continue    # loading: the real title follows
                        self._set(kind, key, field, values[field], stamp(), changed)
            if not wiped:
                for key in shadow[kind]:
                    if key in current[kind] or not self.alive(kind, key):
                        continue
                    if kind == 't' and key not in current['removed']:
                        home = shadow['t'][key]['home']
                        # Deleting a workspace closes its tabs and takes its removal list with it.
                        if not (home.startswith('s:') and home[2:] not in current['s']
                                and home[2:] in shadow['s']):
                            continue    # gone without being closed (a sanitized or lost row): not a close
                    self._set(kind, key, 'alive', False, stamp(), changed)
        for name, sequence in current['seq'].items():
            if name not in ('spaces', 'profiles'):
                # Tabs that stay on this device (local pages) neither take nor move a key.
                sequence = [key for key in sequence if key in self.state['t']]
                before = [key for key in shadow['seq'].get(name) or [] if key in self.state['t']]
            else:
                before = shadow['seq'].get(name)
            if sequence != before or any(
                    key not in shadow['t'] and key not in shadow['s'] and key not in shadow['p'] for key in sequence):
                kind = 's' if name == 'spaces' else 'p' if name == 'profiles' else 't'
                self._reorder(kind, name, sequence, stamp, changed)
        self.shadow = current
        return changed

    def _reorder(self, kind, name, sequence, stamp, changed):
        """Give keys to the fewest entries so that ``sequence`` is their order (longest increasing run kept)."""
        def home_of(key):
            if kind != 't':
                return name
            return self.get('t', key, 'home', '') + '/' + self.get('t', key, 'section', '')
        keys = [(self.get(kind, key, 'order'), key) if home_of(key) == name and self.get(kind, key, 'order') else None
                for key in sequence]
        # Longest strictly increasing subsequence of the existing keys.
        tails, prev = [], [-1] * len(keys)
        for index, item in enumerate(keys):
            if item is None:
                continue
            low, high = 0, len(tails)
            while low < high:
                middle = (low + high) // 2
                if keys[tails[middle]] < item:
                    low = middle + 1
                else:
                    high = middle
            prev[index] = tails[low - 1] if low else -1
            if low == len(tails):
                tails.append(index)
            else:
                tails[low] = index
        keep = set()
        cursor = tails[-1] if tails else -1
        while cursor != -1:
            keep.add(cursor)
            cursor = prev[cursor]
        lower = None
        for index, key in enumerate(sequence):
            if index in keep:
                lower = keys[index][0]
                continue
            upper = next((keys[j][0] for j in range(index + 1, len(sequence)) if j in keep), None)
            if upper is not None and lower is not None and not lower < upper:
                upper = None
            order = between(lower, upper)
            self._set(kind, key, 'order', order, stamp(), changed)
            lower = order

    def project(self, organization):
        """The engine organization with the account's synced fields laid over this device's own."""
        org = copy.deepcopy(organization)
        local = extract(organization)
        now = int(self.now())

        def ordered(kind, keys, local_positions, after=None):
            # Keyed entries by key; one without a key (a page that stays on this device) right after the keyed
            # entry it follows here, so it keeps its place.
            def sort_key(key):
                order = self.get(kind, key, 'order')
                if order:
                    return (order, 0, 0, key)
                if after is not None:
                    return (after.get(key, ''), 1, local_positions.get(key, 1 << 30), key)
                return ('~', 1, local_positions.get(key, 1 << 30), key)
            return sorted(keys, key=sort_key)

        # Profiles.
        by_profile = {p['id']: p for p in org.get('profiles') or [] if p.get('id')}
        profile_ids = [k for k in by_profile if not (k in self.state['p'] and not self.alive('p', k))]
        profile_ids += [k for k in self.state['p'] if self.alive('p', k) and k not in by_profile]
        if not profile_ids:
            profile_ids = list(by_profile)[:1]
        profiles = []
        for key in ordered('p', profile_ids, {k: v['pos'] for k, v in local['p'].items()}):
            profile = by_profile.get(key) or {'id': key, 'favorites': [], 'disabledExtensions': []}
            if key in self.state['p'] and isinstance(self.get('p', key, 'name'), str) and self.get('p', key, 'name'):
                profile['name'] = self.get('p', key, 'name')
            profile.setdefault('name', 'Profile')
            profile['favorites'] = []
            profiles.append(profile)
        # Workspaces.
        by_space = {s['id']: s for s in org.get('spaces') or [] if s.get('id')}
        space_ids = [k for k in by_space if not (k in self.state['s'] and not self.alive('s', k))]
        space_ids += [k for k in self.state['s'] if self.alive('s', k) and k not in by_space]
        if not space_ids:
            space_ids = list(by_space)[:1]
        spaces = []
        for key in ordered('s', space_ids, {k: v['pos'] for k, v in local['s'].items()}):
            space = by_space.get(key) or {
                'id': key, 'pinned': [], 'today': [], 'tabGroups': [], 'split': None, 'splitTitle': None,
                'splitKeepExpanded': False, 'tabSort': {'criterion': 'recent-desc', 'keep': False},
                'activeTabId': None, 'syncRemovedTabIds': []}
            if key in self.state['s']:
                for field, kind in (('name', str), ('icon', str), ('theme', str), ('profileId', str),
                                    ('tabGroups', list), ('tabSort', dict)):
                    value = self.get('s', key, field)
                    if isinstance(value, kind) and value != '':
                        space[field] = copy.deepcopy(value)
            space.setdefault('name', 'Workspace')
            space.setdefault('icon', '🌊')
            space.setdefault('theme', 'aurora')
            space.setdefault('profileId', profiles[0]['id'])
            space['pinned'], space['today'] = [], []
            space['syncRemovedTabIds'] = list(space.get('syncRemovedTabIds') or [])
            spaces.append(space)
        spaces_by_id = {s['id']: s for s in spaces}
        profiles_by_id = {p['id']: p for p in profiles}
        active = org.get('activeSpaceId') if org.get('activeSpaceId') in spaces_by_id else spaces[0]['id']
        # Tabs: every live tab of the account, in its section, with this device's own fields kept.
        local_tabs = {}
        for profile in organization.get('profiles') or []:
            for tab in profile.get('favorites') or []:
                local_tabs.setdefault(tab.get('id'), tab)
        for space in organization.get('spaces') or []:
            for section in ('pinned', 'today'):
                for tab in space.get(section) or []:
                    local_tabs.setdefault(tab.get('id'), tab)
        containers = {}
        positions = {}
        follows = {}
        for name, sequence in local['seq'].items():
            previous = ''
            for index, key in enumerate(sequence):
                positions[key] = index
                order = self.get('t', key, 'order') if key in self.state['t'] else None
                if order and self.alive('t', key):
                    previous = order
                elif key not in self.state['t']:
                    follows[key] = previous
        def place(home, section):
            home = home if isinstance(home, str) else ''
            kind, _, owner = home.partition(':')
            if section == 'favorite':
                if kind != 'p' or owner not in profiles_by_id:
                    home = 'p:' + profiles[0]['id']
            else:
                if section not in ('pinned', 'today'):
                    section = 'today'
                if kind != 's' or owner not in spaces_by_id:
                    home = 's:' + active      # its workspace is gone here: it lands where new tabs land
            return home, section

        for key, values in local['t'].items():
            if key not in self.state['t']:
                containers.setdefault(place(values['home'], values['section']), []).append(key)
        for key in self.state['t']:
            if not self.alive('t', key):
                continue
            containers.setdefault(place(self.get('t', key, 'home', ''), self.get('t', key, 'section', 'today')),
                                  []).append(key)
        for (home, section), keys in containers.items():
            kind, _, owner = home.partition(':')
            target = profiles_by_id[owner]['favorites'] if kind == 'p' else spaces_by_id[owner][section]
            for key in ordered('t', keys, positions, follows):
                tab = copy.deepcopy(local_tabs.get(key)) or {
                    'id': key, 'createdAt': float(now), 'lastAccessed': 0.0, 'keepActive': False,
                    'miniPlayerExcluded': False, 'muted': False, 'openerTabId': None}
                if key in self.state['t']:
                    for field in ('url', 'title', 'favicon'):
                        register = self.state['t'][key].get(field)
                        if register is not None and (isinstance(register[0], str)
                                                     or (field == 'favicon' and register[0] is None)):
                            tab[field] = register[0]
                tab.setdefault('url', 'about:blank')
                tab.setdefault('title', tab['url'])
                tab.setdefault('favicon', None)
                target.append(tab)
        # Closed tabs: named in the workspace they were in here, so the engine closes their pages. A live
        # tab is never named (the engine would drop it).
        live = {tab['id'] for s in spaces for sec in ('pinned', 'today') for tab in s[sec]}
        live |= {tab['id'] for p in profiles for tab in p['favorites']}
        local_home = {}
        for key, values in local['t'].items():
            local_home[key] = values['home']
        for space in spaces:
            space['syncRemovedTabIds'] = [i for i in space['syncRemovedTabIds'] if i not in live]
        for key, values in local['t'].items():
            if key in live:
                continue
            kind, _, owner = values['home'].partition(':')
            space = spaces_by_id.get(owner) if kind == 's' else spaces_by_id.get(active)
            space = space or spaces[0]
            if key not in space['syncRemovedTabIds']:
                space['syncRemovedTabIds'].append(key)
        for space in spaces:
            removed = space['syncRemovedTabIds']
            if len(removed) > MAX_REMOVED_KEPT:
                space['syncRemovedTabIds'] = removed[-MAX_REMOVED_KEPT:]
            if space.get('activeTabId') not in {t['id'] for sec in ('pinned', 'today') for t in space[sec]}:
                space['activeTabId'] = None
        org['profiles'], org['spaces'], org['activeSpaceId'] = profiles, spaces, active
        return org

    def applied(self, organization):
        """The engine now holds ``organization`` (a projection): it is the new shadow."""
        self.shadow = extract(organization)

    def snapshot(self):
        return copy.deepcopy(self.state)
