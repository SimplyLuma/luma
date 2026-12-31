# SPDX-License-Identifier: Apache-2.0
"""Drive lpac over the owned-FD wire against a synthetic eUICC. No modem, no network."""
import json, os, socket, struct, subprocess, sys, threading

MAGIC = 0x4C415031
CONNECT, OPEN, TRANSMIT, CLOSE, DISCONNECT = 1, 2, 3, 4, 5
ICCIDS = ['8900000000000000011', '8900000000000000029']  # synthetic


def tlv(tag, value):
    n = len(value)
    size = bytes([n]) if n < 128 else b'\x81' + bytes([n]) if n < 256 else b'\x82' + n.to_bytes(2, 'big')
    return bytes.fromhex(tag) + size + value


def swapped(iccid):
    digits = iccid.ljust(20, 'F')
    return bytes.fromhex(''.join(digits[i + 1] + digits[i] for i in range(0, 20, 2)))


class Card(threading.Thread):
    def __init__(self, sock):
        super().__init__(daemon=True)
        self.part = 256
        self.sock, self.enabled, self.pending, self.ops, self.changes = sock, 0, b'', [], []

    def profiles(self):
        rows = b''.join(tlv('e3', tlv('5a', swapped(i)) + tlv('4f', bytes.fromhex('a0000005591010ffffffff89000010%02x' % (n + 16) + '00'))
                                  + tlv('9f70', bytes([n == self.enabled])) + tlv('91', b'Test') + tlv('92', b'Plan %d' % n)
                                  + tlv('95', b'\x02')) for n, i in enumerate(ICCIDS))
        return tlv('bf2d', tlv('a0', rows))

    def es10(self, data):
        if data.startswith(b'\xbf\x2d'):
            return self.profiles()
        if data[:2] in (b'\xbf\x31', b'\xbf\x32', b'\xbf\x33'):
            for n, i in enumerate(ICCIDS):
                if swapped(i) in data:
                    self.changes.append((data[1], n))
                    self.enabled = n if data[1] == 0x31 else self.enabled
                    return data[:2] + b'\x03\x80\x01\x00'
            return data[:2] + b'\x03\x80\x01\x01'
        return None

    def apdu(self, a):
        if a[1] == 0xC0:
            n = min(a[4] or 256, self.part)
            out, self.pending = self.pending[:n], self.pending[n:]
        elif a[1] == 0xE2:
            answer = self.es10(a[5:5 + a[4]])
            if answer is None:
                return b'\x6a\x88'
            self.pending, out = answer, b''
        else:
            return b'\x90\x00'
        return out + (b'\x61' + bytes([min(len(self.pending), 255)]) if self.pending else b'\x90\x00')

    def run(self):
        while (m := self.sock.recv(1 << 17)):
            magic, seq, op, n = struct.unpack('>4I', m[:16])
            assert magic == MAGIC and n == len(m) - 16
            self.ops.append(op)
            reply = b'\x01' if op == OPEN else self.apdu(m[16:]) if op == TRANSMIT else b''
            self.sock.send(struct.pack('>4I', MAGIC, seq, 0, len(reply)) + reply)


def run(card_state, *args, stdin='', card_type=Card):
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    card = card_type(ours)
    card.enabled = card_state
    card.start()
    assert not any(i in a for a in args for i in ICCIDS)
    env = dict(os.environ, LPAC_APDU='luma_mm_fd', LPAC_APDU_LUMA_FD=str(theirs.fileno()), LPAC_HTTP='curl')
    p = subprocess.run([sys.argv[1], 'profile', *args], input=stdin, text=True, env=env,
                       capture_output=True, pass_fds=[theirs.fileno()], timeout=30)
    theirs.close()
    card.join(5)
    result = [json.loads(x) for x in p.stdout.splitlines() if x.startswith('{')]
    payload = result[-1]['payload'] if result else {}
    return card, p, payload


card, p, out = run(0, 'list')
assert out.get('code') == 0, (p.returncode, p.stdout, p.stderr)
assert [(r['iccid'], r['profileState']) for r in out['data']] == [(ICCIDS[0], 'enabled'), (ICCIDS[1], 'disabled')], out
assert card.changes == [], 'listing must not change a profile'
assert card.ops[0] == CONNECT and card.ops[-2:] == [CLOSE, DISCONNECT], card.ops

for operation, tail, tag in (('enable', ['0'], 0x31), ('disable', ['0'], 0x32), ('delete', [], 0x33)):
    card, p, out = run(0, operation, '-', *tail, stdin=ICCIDS[1] + '\n')
    assert out.get('code') == 0 and card.changes == [(tag, 1)], (operation, p.returncode, p.stdout, p.stderr, card.changes)
    assert ICCIDS[1] not in p.stdout + p.stderr, operation + ' printed the selector'
    card, p, out = run(0, operation, '-', *tail, stdin='not-a-selector\n')
    assert out.get('code') != 0 and card.changes == [], operation + ' accepted a bad selector'

# A plan arrives in more than 512 calls; the same number of them carries one long answer here.
class Slow(Card):
    def __init__(self, sock):
        super().__init__(sock)
        self.part = 1

    def profiles(self):
        return tlv('bf2d', tlv('a0', b''.join(
            tlv('e3', tlv('5a', swapped(i)) + tlv('9f70', b'\0') + tlv('91', b'T' * 32) + tlv('92', b'P' * 64) + tlv('90', b'N' * 64)
                + tlv('95', b'\x02')) for i in ICCIDS * 2)))


card, p, out = run(0, 'list', card_type=Slow)
assert out.get('code') == 0 and len(out['data']) == 4 and len(card.ops) > 512, (len(card.ops), p.returncode, p.stdout[-300:], p.stderr)

# Without an inherited descriptor there is no card and no other backend is tried.
p = subprocess.run([sys.argv[1], 'profile', 'list'], capture_output=True, text=True, timeout=30,
                   env=dict(os.environ, LPAC_APDU='luma_mm_fd', LPAC_HTTP='curl'))
assert p.returncode != 0, p.stdout
print('lpac owned-FD: list, enable, disable, delete, bad selector and no card passed')
