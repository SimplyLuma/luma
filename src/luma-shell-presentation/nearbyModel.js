// SPDX-License-Identifier: GPL-2.0-or-later
// Quick Options › Nearby without a Shell: what is said about who can send to
// this device, and what a choice sets. No gi imports, so the build's %check
// runs it under plain gjs against the real service (luma-nearby-hand,
// tests/who_can_send.py).
//
// Everything comes from org.projectluma.Nearby1.Hand and goes back there:
// that service receives the files, and Settings › Nearby shows and sets the
// same properties. It also passes the choice on to Beam. The words are
// Settings' words; both are held to luma-nearby-hand's who-can-send.json.

export const BUS_NAME = 'org.projectluma.Nearby1.Hand';
export const OBJECT_PATH = '/org/projectluma/Nearby1';

export const HandIface = `<node><interface name="org.projectluma.Nearby1.Hand">
<property name="Version" type="u" access="read"/>
<property name="Reach" type="s" access="read"/>
<property name="ReachRevertsAt" type="x" access="read"/>
<property name="AskFirst" type="b" access="read"/>
<property name="DeviceName" type="s" access="read"/>
<property name="BeamOpen" type="b" access="read"/>
<property name="Saved" type="u" access="read"/>
<method name="SetReach"><arg name="reach" type="s" direction="in"/></method>
<method name="SetAskFirst"><arg name="ask_first" type="b" direction="in"/></method>
<method name="Cancel"><arg name="id" type="s" direction="in"/></method>
<method name="Answer"><arg name="offer_id" type="s" direction="in"/><arg name="decision" type="s" direction="in"/></method>
<signal name="PeersChanged"><arg name="peers" type="aa{sv}"/></signal>
<signal name="OfferReceived"><arg name="offer" type="a{sv}"/></signal>
<signal name="Progress"><arg name="id" type="s"/><arg name="done" type="t"/><arg name="total" type="t"/></signal>
<signal name="Finished"><arg name="id" type="s"/><arg name="outcome" type="s"/><arg name="receipt" type="a{sv}"/></signal>
</interface></node>`;

export const REACH = Object.freeze(['nobody', 'my-devices', 'contacts', 'everyone']);

// The service's properties as this page needs them.
export function stateOf(proxy) {
    return {
        reach: REACH.includes(proxy?.Reach) ? proxy.Reach : 'nobody',
        revertsAt: Number(proxy?.ReachRevertsAt ?? 0),
        askFirst: !!proxy?.AskFirst,
        name: proxy?.DeviceName ?? '',
        beamOpen: !!proxy?.BeamOpen,
        saved: Number(proxy?.Saved ?? 0),
    };
}

// "9:41".
export function countdown(revertsAt, now) {
    const left = Math.max(0, Math.round(revertsAt - now));
    return `${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')}`;
}

export function reachTitle(reach) {
    return {
        nobody: () => _('Nobody'), 'my-devices': () => _('My devices'), contacts: () => _('Contacts'),
        everyone: () => _('Everyone for 10 minutes'),
    }[reach]();
}

// Everything the page and its tile say. `phone`: the Shell is a phone's;
// `now`: seconds since 1970.
export function page(state, {phone = false, now = 0} = {}) {
    const {reach, name, beamOpen} = state;
    const everyone = reach === 'everyone';
    const left = everyone && state.revertsAt ? countdown(state.revertsAt, now) : '';
    const unseen = phone ? _('This phone can’t be seen')
        : name ? _('%s can’t be seen').format(name) : _('This computer can’t be seen');
    const line = {
        // Beam is still seen by more: "can’t be seen" would be wrong then.
        nobody: beamOpen ? _('Nobody can send you anything') : unseen,
        'my-devices': _('Only devices you saved as yours'),
        contacts: _('Only devices you saved, yours and other people’s'),
        everyone: left ? _('%s left · then it goes back').format(left)
            : _('Anyone nearby can ask to send you something, then it goes back'),
    };
    const notes = [];
    if (beamOpen)
        notes.push(_('It can still be found with Beam. Change that in Displays, under Beam.'));
    if (!state.saved)
        notes.push(_('For now, others can send you something only with Everyone'));
    const short = everyone ? _('Everyone') : reachTitle(reach);
    return {
        heading: phone ? _('Who can see this phone')
            : name ? _('Who can see %s').format(name) : _('Who can see this computer'),
        rows: REACH.map(r => ({reach: r, title: reachTitle(r), line: line[r], current: r === reach})),
        notes,
        // The service says true while everyone can send; the switch rests then.
        ask: {title: _('Ask before receiving'), on: state.askFirst, fixed: everyone,
            line: _('From contacts. Your own devices never ask, strangers always do.')},
        tile: {
            lit: reach !== 'nobody',
            subtitle: left ? `${short} · ${left}` : short,
            accessible: left ? _('Nearby: everyone, %s left').format(left) : _('Nearby: %s').format(short),
        },
    };
}

// What a row and the switch do: a method of the service and its argument.
export function chooseReach(state, reach) {
    return reach === state.reach || !REACH.includes(reach) ? null : ['SetReach', reach];
}

export function chooseAsk(state, on) {
    return state.reach === 'everyone' ? null : ['SetAskFirst', on];
}
