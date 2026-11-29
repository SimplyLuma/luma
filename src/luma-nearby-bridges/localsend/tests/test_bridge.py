# SPDX-License-Identifier: Apache-2.0
"""Two bridge instances talking LocalSend 2 over loopback, driven through bridge/1."""
import json
import os
import queue
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

BRIDGE = Path(__file__).resolve().parents[1] / 'luma-nearby-bridge-localsend'


def free_port(kind):
    with socket.socket(socket.AF_INET, kind) as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


class Bridge:
    def __init__(self, staging, port, udp_port, peer_udp_port):
        self.events = queue.Queue()
        self.seen = []
        self.staging = staging
        self.proc = subprocess.Popen(
            [sys.executable, str(BRIDGE), '--staging', str(staging), '--port', str(port),
             '--udp-port', str(udp_port), '--interface', '127.0.0.1',
             '--announce-to', '127.0.0.1:%d' % peer_udp_port],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.proc.stdout:
            self.events.put(json.loads(line))

    def send(self, **msg):
        self.proc.stdin.write(json.dumps(msg) + '\n')
        self.proc.stdin.flush()

    def expect(self, timeout=15, **match):
        for e in self.seen:
            if all(e.get(k) == v for k, v in match.items()):
                self.seen.remove(e)
                return e
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise AssertionError('no event %r; got %r' % (match, self.seen))
            try:
                e = self.events.get(timeout=left)
            except queue.Empty:
                continue
            if all(e.get(k) == v for k, v in match.items()):
                return e
            self.seen.append(e)

    def close(self):
        self.proc.stdin.close()
        self.proc.wait(10)


@pytest.fixture
def pair(tmp_path):
    ports = [free_port(socket.SOCK_STREAM) for _ in range(2)]
    udp = [free_port(socket.SOCK_DGRAM) for _ in range(2)]
    (tmp_path / 'a').mkdir()
    (tmp_path / 'b').mkdir()
    a = Bridge(tmp_path / 'a', ports[0], udp[0], udp[1])
    b = Bridge(tmp_path / 'b', ports[1], udp[1], udp[0])
    a.send(op='start', v=1, name='Alpha', kind='computer', receive=True)
    b.send(op='start', v=1, name='Beta', kind='phone', receive=True)
    assert a.expect(ev='ready')['caps'] == ['send', 'receive']
    b.expect(ev='ready')
    a.send(op='discover', on=True)
    b.send(op='discover', on=True)
    peer_b = a.expect(ev='peer')['peer']
    peer_a = b.expect(ev='peer')['peer']
    yield a, b, peer_a, peer_b
    a.close()
    b.close()


def test_discovery(pair):
    a, b, peer_a, peer_b = pair
    assert peer_b['name'] == 'Beta' and peer_b['kind'] == 'phone' and peer_b['addr'] == '127.0.0.1'
    assert peer_a['name'] == 'Alpha' and peer_a['kind'] == 'computer'
    assert peer_a['id'].startswith('localsend:') and len(peer_a['id']) == len('localsend:') + 64


def test_send_file(pair, tmp_path):
    a, b, peer_a, peer_b = pair
    src = tmp_path / 'photo.jpg'
    data = os.urandom(300_000)
    src.write_bytes(data)
    a.send(op='send', id='t1', peer=peer_b['id'],
           items=[{'path': str(src), 'name': 'photo.jpg', 'mime': 'image/jpeg', 'size': len(data)}])
    offer = b.expect(ev='offer')
    assert offer['peer']['id'] == peer_a['id']
    assert offer['items'] == [{'name': 'photo.jpg', 'mime': 'image/jpeg', 'size': len(data)}]
    b.send(op='answer', id=offer['id'], decision='accept')
    received = b.expect(ev='received', id=offer['id'])
    assert received['files'] == [{'path': 'photo.jpg', 'name': 'photo.jpg', 'mime': 'image/jpeg',
                                  'size': len(data)}]
    assert (b.staging / 'photo.jpg').read_bytes() == data
    assert a.expect(ev='done', id='t1')['outcome'] == 'sent'
    assert a.expect(ev='progress', id='t1')['total'] == len(data)
    assert sorted(os.listdir(b.staging)) == ['photo.jpg']


def test_send_text(pair):
    a, b, _, peer_b = pair
    a.send(op='send', id='t2', peer=peer_b['id'], items=[{'text': 'hello there', 'mime': 'text/plain'}])
    offer = b.expect(ev='offer')
    assert offer['preview'] == {'text': 'hello there'}
    b.send(op='answer', id=offer['id'], decision='accept')
    received = b.expect(ev='received', id=offer['id'])
    assert received['texts'] == ['hello there'] and received['files'] == []
    assert a.expect(ev='done', id='t2')['outcome'] == 'sent'
    assert os.listdir(b.staging) == []


def test_decline_and_block(pair, tmp_path):
    a, b, _, peer_b = pair
    for n, decision in enumerate(('decline', 'block')):
        a.send(op='send', id='d%d' % n, peer=peer_b['id'], items=[{'text': 'x'}])
        offer = b.expect(ev='offer')
        b.send(op='answer', id=offer['id'], decision=decision)
        assert b.expect(ev='done', id=offer['id'])['outcome'] == 'declined'
        assert a.expect(ev='done', id='d%d' % n)['outcome'] == 'declined'


def test_receive_off_declines(pair):
    a, b, _, peer_b = pair
    b.send(op='reach', receive=False)
    a.send(op='send', id='t3', peer=peer_b['id'], items=[{'text': 'x'}])
    assert a.expect(ev='done', id='t3')['outcome'] == 'declined'


def test_names_stay_in_staging(pair, tmp_path):
    a, b, _, peer_b = pair
    src = tmp_path / 'x'
    src.write_bytes(b'abc')
    a.send(op='send', id='t4', peer=peer_b['id'],
           items=[{'path': str(src), 'name': '../../escape.txt', 'mime': 'text/plain', 'size': 3}])
    offer = b.expect(ev='offer')
    b.send(op='answer', id=offer['id'], decision='accept')
    assert b.expect(ev='received', id=offer['id'])['files'][0]['path'] == 'escape.txt'
    assert (b.staging / 'escape.txt').read_bytes() == b'abc'
    assert not (tmp_path / 'escape.txt').exists()


def test_sender_cancels_pending_offer(pair):
    a, b, _, peer_b = pair
    a.send(op='send', id='t5', peer=peer_b['id'], items=[{'text': 'x'}])
    offer = b.expect(ev='offer')
    a.send(op='cancel', id='t5')
    assert a.expect(ev='done', id='t5')['outcome'] == 'cancelled'
    assert b.expect(ev='done', id=offer['id'])['outcome'] == 'cancelled'


def test_unknown_peer_fails(pair):
    a, _, _, _ = pair
    a.send(op='send', id='t6', peer='localsend:nope', items=[{'text': 'x'}])
    done = a.expect(ev='done', id='t6')
    assert done['outcome'] == 'failed' and done['reason'] == 'unknown peer'
