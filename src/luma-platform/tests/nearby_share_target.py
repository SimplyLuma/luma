# SPDX-License-Identifier: Apache-2.0
"""Nearby in the share sheet and the share panel against a stand-in org.projectluma.Nearby1.Hand on the session
bus (run under dbus-run-session): the target follows the bus name, discovery is held while the list is open,
rows are grouped in trust order without protocol names, tap sends, Progress/Finished drive the row, a second tap
cancels, Use a code shows the service's digits."""
import time

import gi

gi.require_version('Gtk', '4.0')
from gi.repository import Gio, GLib, Gtk  # noqa: E402
from luma_appkit import ShareSheet, ShareSubject, install_appkit, install_lumaui  # noqa: E402
from luma_appkit.bar_share import SharePanel, default_targets  # noqa: E402
from luma_appkit.bar_nearby import (BUS_NAME, OBJECT_PATH, NearbyPeer, NearbySends, NearbyService,  # noqa: E402
                                    group_peers, nearby_items)

XML = '''<node><interface name="org.projectluma.Nearby1.Hand">
 <method name="StartDiscovery"/><method name="StopDiscovery"/>
 <method name="GetPeers"><arg name="peers" type="aa{sv}" direction="out"/></method>
 <method name="Send"><arg name="peer_id" type="s" direction="in"/><arg name="items" type="aa{sv}" direction="in"/>
  <arg name="transfer_id" type="s" direction="out"/></method>
 <method name="Cancel"><arg name="id" type="s" direction="in"/></method>
 <method name="ShowCode"><arg name="code" type="s" direction="out"/></method>
 <signal name="PeersChanged"><arg name="peers" type="aa{sv}"/></signal>
 <signal name="Progress"><arg name="id" type="s"/><arg name="done" type="t"/><arg name="total" type="t"/></signal>
 <signal name="Finished"><arg name="id" type="s"/><arg name="outcome" type="s"/><arg name="receipt" type="a{sv}"/></signal>
</interface></node>'''


def peer(i, name, kind, trust, route, **extra):
    d = {'id': GLib.Variant('s', i), 'name': GLib.Variant('s', name), 'kind': GLib.Variant('s', kind),
         'trust': GLib.Variant('s', trust), 'verified': GLib.Variant('b', trust != 'everyone'),
         'route': GLib.Variant('s', route), 'routes': GLib.Variant('as', [route])}
    d.update({k: GLib.Variant('b' if isinstance(v, bool) else 's', v) for k, v in extra.items()})
    return d


PEERS = [peer('e1', "Alex's phone", 'phone', 'everyone', 'quickshare'),
         peer('m1', 'Surface Pro 11', 'tablet', 'my-device', 'hand'),
         peer('c1', 'Pixel 9', 'phone', 'contact', 'localsend', contact='Priya Raman'),
         peer('m2', 'Pixel 9 Pro Fold', 'phone', 'my-device', 'hand', away=True),
         peer('e2', "Jordan's laptop", 'computer', 'everyone', 'airdrop')]


class StandIn:
    def __init__(self, connection):
        self.connection, self.calls, self.n = connection, [], 0
        self.reg = connection.register_object(OBJECT_PATH, Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0],
                                              self.method, None, None)
        self.own = None

    def method(self, _c, _sender, _path, _iface, name, params, invocation):
        self.calls.append((name, params.unpack()))
        if name == 'GetPeers':
            invocation.return_value(GLib.Variant('(aa{sv})', (PEERS,)))
        elif name == 'Send':
            self.n += 1
            invocation.return_value(GLib.Variant('(s)', (f't{self.n}',)))
        elif name == 'ShowCode':
            invocation.return_value(GLib.Variant('(s)', ('4831',)))
        else:
            invocation.return_value(None)

    def emit(self, signal, params):
        self.connection.emit_signal(None, OBJECT_PATH, BUS_NAME, signal, params)

    def names(self):
        return [c[0] for c in self.calls]


def spin(until, timeout=3.0):
    end = time.monotonic() + timeout
    ctx = GLib.MainContext.default()
    while time.monotonic() < end:
        while ctx.pending():
            ctx.iteration(False)
        if until():
            return True
        ctx.iteration(False)
        time.sleep(0.005)
    return until()


def texts(widget):
    out = []
    if isinstance(widget, Gtk.Label) and widget.get_visible():
        out.append(widget.get_label())
    child = widget.get_first_child()
    while child is not None:
        if child.get_visible():
            out += texts(child)
        child = child.get_next_sibling()
    return out


# ── pure parts ──────────────────────────────────────────────────────────────
peers = [NearbyPeer.from_dict(p) for p in GLib.Variant('aa{sv}', PEERS).unpack()]
assert [(h, [p.id for p in ps]) for h, ps in group_peers(peers)] == [
    ('My devices', ['m1', 'm2']), ('Contacts', ['c1']), ('Everyone', ['e1', 'e2'])]
assert peers[0].line == 'Not verified' and peers[2].title == 'Priya Raman' and peers[2].line == 'Pixel 9 · nearby'
assert peers[3].line == 'Over the internet' and peers[1].line == 'Nearby' and peers[4].glyph == 'laptop'
assert NearbyPeer.from_dict({'id': 'x', 'trust': 'bogus'}).trust == 'everyone'
sends = NearbySends()
sends.started(peers[2], 't9')
assert sends.state('c1') == ('waiting', 0.0) and sends.busy('c1') == 't9'
sends.progress('t9', 0, 100)
assert sends.state('c1')[0] == 'waiting'
sends.progress('t9', 25, 100)
assert sends.state('c1') == ('sending', 0.25) and NearbySends.words(*sends.state('c1')) == 'Sending · 25%'
assert sends.finished('t9', 'sent') == 'c1' and sends.state('c1') == ('sent', 1.0) and not sends.busy('c1')
sends.started(peers[1], 't10')
assert sends.state('m1')[0] == 'sending'
sends.finished('t10', 'cancelled')
assert sends.state('m1') == ('', 0.0)
sends.started(peers[0], 't11')
sends.finished('t11', 'declined')
assert NearbySends.words(*sends.state('e1')) == 'They said no'
assert nearby_items([{'path': '/a'}, {'text': 'hi', 'name': 'n'}]).unpack() == [{'path': '/a'}, {'text': 'hi', 'name': 'n'}]
for bad in ({}, {'path': '/a', 'uri': 'x'}):
    try:
        nearby_items([bad])
        raise AssertionError('accepted ' + repr(bad))
    except ValueError:
        pass

# ── against the stand-in ────────────────────────────────────────────────────
assert Gtk.init_check(), 'Actual GTK display is required.'
install_appkit(); install_lumaui()
bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
items = ({'path': '/tmp/a.jpg'}, {'path': '/tmp/b.jpg'}, {'path': '/tmp/c.jpg'})
subject = ShareSubject('3 photos', '14 MB', image=True, items=items)

# Without the name on the bus the target is left out, and an app's default Nearby tile too.
service = NearbyService(connection=bus)
spin(lambda: False, 0.2)
sheet = ShareSheet(subject, targets=default_targets(subject), nearby=service)
assert 'nearby' not in [t.key for t in sheet.shown_targets()], sheet.shown_targets()
panel = SharePanel(subject=subject, nearby=service)
assert 'nearby' not in [t[2] for t in panel.shown_targets()]
# Without items nothing changes: the app's own Nearby tile stays.
plain = ShareSheet(ShareSubject('Doc'), targets=default_targets(ShareSubject('Doc')))
assert 'nearby' in [t.key for t in plain.shown_targets()] and plain.nearby is None

stand = StandIn(bus)
stand.own = Gio.bus_own_name_on_connection(bus, BUS_NAME, Gio.BusNameOwnerFlags.NONE, None, None)
assert spin(lambda: service.available), 'the service never appeared'
keys = [t.key for t in sheet.shown_targets()]
assert keys.index('nearby') == keys.index('mail') + 1, keys
assert 'nearby' in [t[2] for t in panel.shown_targets()]

sheet._open_nearby()
view = sheet.nearby_view
assert view is not None and not sheet.head.get_visible()
assert spin(lambda: len(view.rows) == 5), view.rows
assert stand.names().count('StartDiscovery') == 1 and view.looking.get_visible()
shown = texts(view)
for word in ('Nearby', 'Looking', '3 photos', '14 MB', 'My devices', 'Contacts', 'Everyone', 'Use a code',
             'Not verified', 'Priya Raman', 'Pixel 9 · nearby', 'Over the internet'):
    assert word in shown, (word, shown)
assert shown.index('My devices') < shown.index('Contacts') < shown.index('Everyone') < shown.index('Use a code')
assert not any(p in ' '.join(shown).lower() for p in ('quickshare', 'quick share', 'localsend', 'airdrop', 'hand'))
assert view.rows['e1'][0].has_css_class('unverified') and not view.rows['m1'][0].has_css_class('unverified')

# Tap one of your devices: Send with the items; Progress then Finished drive the row.
view.tapped(next(p for p in view.peer_list if p.id == 'm1'))
assert spin(lambda: view.rows['m1'][1].get_label() == 'Sending · 0%'), view.rows['m1'][1].get_label()
name, (pid, sent_items) = stand.calls[-1]
assert name == 'Send' and pid == 'm1' and sent_items == list(items), stand.calls[-1]
stand.emit('Progress', GLib.Variant('(stt)', ('t1', 50, 100)))
assert spin(lambda: view.rows['m1'][1].get_label() == 'Sending · 50%')
stand.emit('Finished', GLib.Variant('(ssa{sv})', ('t1', 'sent', {})))
assert spin(lambda: view.rows['m1'][1].get_label() == 'Sent') and view.rows['m1'][0].has_css_class('sent')

# A contact must accept first; tapping again cancels.
priya = next(p for p in view.peer_list if p.id == 'c1')
view.tapped(priya)
assert spin(lambda: view.rows['c1'][1].get_label() == 'Waiting for them to accept')
assert view.rows['c1'][2].get_first_child() is not None
view.tapped(priya)
assert spin(lambda: stand.names()[-1] == 'Cancel') and stand.calls[-1][1] == ('t2',)
assert view.rows['c1'][1].get_label() == 'Pixel 9 · nearby'

# PeersChanged redraws the list.
stand.emit('PeersChanged', GLib.Variant('(aa{sv})', (PEERS[1:2],)))
assert spin(lambda: list(view.rows) == ['m1'])

# Use a code: the service's digits in wells.
view.service.show_code(view._code_ready)
assert spin(lambda: view.code == '4831')
wells = [w for w in texts(view.code_box) if len(w) == 1]
assert sorted(wells) == sorted('4831'), wells
assert 'It works once, for the next 2 minutes.' in texts(view.code_box)

# Back lets go of discovery and redraws the targets.
sheet._close_nearby()
assert spin(lambda: 'StopDiscovery' in stand.names()) and sheet.nearby_view is None and sheet.head.get_visible()

# The share panel opens the same list in place; the name going away closes it and hides the tile.
panel._chose('nearby', None)
assert panel.nearby_view is not None and not panel.tiles.get_visible()
assert spin(lambda: stand.names().count('StartDiscovery') == 2)
sheet._open_nearby()
Gio.bus_unown_name(stand.own)
assert spin(lambda: not service.available)
assert panel.nearby_view is None and 'nearby' not in [t[2] for t in panel.shown_targets()]
assert sheet.nearby_view is None and 'nearby' not in [t.key for t in sheet.shown_targets()]
sheet.close()
panel._let_go()
service.close()
print('nearby share target: ok')
