#!/usr/bin/env python3
"""Call history and contacts through the `full` build on an emulator: calls.read and contacts.read.

The emulator console rings the phone from a synthetic number and hangs up (a missed call
in CallLog); a synthetic contact is inserted through the contacts provider. The desktop
reads both and checks them with the same validator CompanionRead uses.

    PYTHONPATH=src/luma-continuity python3 src/luma-connect-android/tools/emulator_phone_data_e2e.py \
        --adb ~/Library/Android/sdk/platform-tools/adb \
        --apk src/luma-connect-android/app/build/outputs/apk/full/debug/app-full-debug.apk
"""
import argparse
import os
from pathlib import Path
import queue
import secrets
import subprocess
import sys
import tempfile
import time

os.environ['LUMA_CONNECT_TEST_LOOPBACK'] = '1'
from luma_continuity.bootstrap import create_identity  # noqa: E402
from luma_continuity.companion import CompanionListener, DesktopAdapters, PairingSession, call  # noqa: E402
from luma_continuity.companion_desktop import validate_read_result  # noqa: E402

PACKAGE = 'org.projectluma.connect'
NUMBER = '5550142'
NAME = 'Synthetic Caller'


def adb(binary, *args, check=True, timeout=60):
    result = subprocess.run([binary, *args], capture_output=True, text=True, timeout=timeout)
    if check and result.returncode != 0:
        raise RuntimeError(f'adb {" ".join(args)}: {result.stderr.strip()}')
    return result.stdout


def step(name, ok, detail=''):
    print(f'{"PASS" if ok else "FAIL"}  {name}{"  " + detail if detail else ""}', flush=True)
    return ok


def add_contact(binary):
    adb(binary, 'shell', 'content', 'insert', '--uri', 'content://com.android.contacts/raw_contacts',
        '--bind', 'account_type:n:', '--bind', 'account_name:n:')
    rows = adb(binary, 'shell', 'content', 'query', '--uri', 'content://com.android.contacts/raw_contacts', '--projection', '_id')
    raw = max(int(part.split('=', 1)[1]) for part in rows.split() if part.startswith('_id='))
    for mime, value in (('vnd.android.cursor.item/name', NAME), ('vnd.android.cursor.item/phone_v2', NUMBER)):
        adb(binary, 'shell', 'content', 'insert', '--uri', 'content://com.android.contacts/data',
            '--bind', f'raw_contact_id:i:{raw}', '--bind', f'mimetype:s:{mime}', '--bind', f"data1:s:'{value}'")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--adb', required=True)
    parser.add_argument('--apk', required=True)
    options = parser.parse_args()
    binary = os.path.expanduser(options.adb)
    adb(binary, 'install', '-r', '-g', options.apk, timeout=180)
    adb(binary, 'shell', 'pm', 'clear', PACKAGE)
    for permission in ('POST_NOTIFICATIONS', 'READ_CALL_LOG', 'READ_CONTACTS'):
        adb(binary, 'shell', 'pm', 'grant', PACKAGE, f'android.permission.{permission}', check=False)
    add_contact(binary)
    adb(binary, 'emu', 'gsm', 'call', NUMBER)
    time.sleep(3)
    adb(binary, 'emu', 'gsm', 'cancel', NUMBER)
    adb(binary, 'forward', 'tcp:47811', 'tcp:47811')
    results = []
    with tempfile.TemporaryDirectory() as temp:
        directory = Path(temp) / 'identity'
        create_identity(directory)
        adapters = DesktopAdapters(directory, downloads=Path(temp) / 'Downloads')
        listener = CompanionListener(directory, addresses=['127.0.0.1'], adapter_factory=adapters.for_peer, port=0,
                                     after=adapters.after_request)
        port = listener.start()
        paired = queue.Queue()
        session = PairingSession(directory, name='Phone Desk', addresses=['127.0.0.1'], listen_port=port,
                                 phone_to_desktop=['device.status'], desktop_to_phone=['calls.read', 'contacts.read'],
                                 on_paired=paired.put)
        uri = session.start().replace('host=127.0.0.1', 'host=10.0.2.2')
        try:
            adb(binary, 'shell', 'am', 'start', '-W', '-a', 'android.intent.action.VIEW', '-d', f"'{uri}'", PACKAGE)
            result = paired.get(timeout=40)
            fingerprint = result['fingerprint']
            results.append(step('phone offers call history and contacts in the full build',
                                {'calls.read', 'contacts.read'} <= set(result['outgoing']), str(result['outgoing'])))
            time.sleep(4)
            calls = None
            for _ in range(10):
                receipt = call(directory, fingerprint, 'calls.read', {'operation': 'history', 'limit': 20})
                calls = receipt.get('result') or {}
                if any(row.get('address', '').endswith(NUMBER) for row in calls.get('calls') or []): break
                time.sleep(1)
            checked = validate_read_result('calls.read', 20, calls)
            row = next((r for r in checked['calls'] if r['address'].endswith(NUMBER)), None)
            results.append(step('the missed call is in calls.read history as a CallRecord', row is not None
                                and row['direction'] == 'incoming' and row['outcome'] == 'missed' and row['uid'].startswith('android-call:'), str(row)))
            receipt = call(directory, fingerprint, 'contacts.read', {'search': 'Synthetic', 'limit': 5})
            checked = validate_read_result('contacts.read', 5, receipt.get('result'))
            contact = next((c for c in checked['contacts'] if c['name'] == NAME), None)
            results.append(step('contacts.read finds the contact with its number as a ContactRecord',
                                contact is not None and contact['phone'] == NUMBER, str(contact)))
            receipt = call(directory, fingerprint, 'calls.read', {'operation': 'snapshot'})
            results.append(step('live call snapshots are refused (Bluetooth hands-free owns live calls)',
                                'calls' not in (receipt.get('result') or {}), str(receipt.get('result'))))
        finally:
            listener.stop()
            session.cancel()
            adb(binary, 'forward', '--remove', 'tcp:47811', check=False)
    print(f'{sum(results)}/{len(results)} checks passed')
    return 0 if all(results) else 1


if __name__ == '__main__':
    sys.exit(main())
