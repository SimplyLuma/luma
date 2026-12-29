# SPDX-License-Identifier: Apache-2.0
"""Bounded cloud request contract shared by the Connect UI and native owner."""
import json

SERVICES = frozenset({'calendar', 'notes', 'contacts', 'photos', 'world-clocks',
                     'weather-places', 'messages', 'calls', 'leaf-books', 'tide-sources'})

def command_plan(request):
    """No executable, path, arbitrary option, hub URL or credential is accepted."""
    if not isinstance(request, dict) or set(request) != {'operation', 'values'}:
        raise ValueError('A typed Connect operation is required.')
    operation, values = request['operation'], request['values']
    if not isinstance(values, dict):
        raise ValueError('Typed operation values are required.')
    if operation in {'status', 'sync', 'invite'} and not values:
        return {'status': (['status', '--json'], 45), 'sync': (['push'], 300),
                'invite': (['invite'], 60)}[operation] + (None,)
    if operation == 'service' and set(values) == {'id', 'enabled'}:
        if values['id'] not in SERVICES or type(values['enabled']) is not bool:
            raise ValueError('A maintained service and explicit switch are required.')
        return ['service', values['id'], 'on' if values['enabled'] else 'off'], 180, None
    if operation == 'start' and set(values) == {'on'}:
        if type(values['on']) is not bool: raise ValueError('An explicit answer is required.')
        return ['start', 'on' if values['on'] else 'later'], 300, None
    if operation == 'library' and set(values) == {'choice', 'account', 'device', 'services'}:
        import re
        services = values['services']
        if (values['choice'] not in ('adopt', 'keep')
                or not isinstance(values['account'], str) or not re.fullmatch('[0-9a-f]{64}', values['account'])
                or not isinstance(values['device'], str) or not re.fullmatch('[A-Za-z0-9][A-Za-z0-9-]{0,127}', values['device'])
                or not isinstance(services, list) or not services or not all(isinstance(s, str) and s in SERVICES for s in services)
                or len(set(services)) != len(services)):
            raise ValueError('An answer names the account, device and services it was given for.')
        return [values['choice'], '--account', values['account'], '--device', values['device'],
                '--services', ','.join(services)], 300, None
    if operation == 'photos' and set(values) == {'answer'}:
        if values['answer'] not in ('lock', 'not-now', 'delete', 'keep'):
            raise ValueError('That is not an answer.')
        return ['photos', values['answer']], 600, None
    if operation == 'sign-out' and set(values) == {'device'}:
        device = values['device']
        if not isinstance(device, str) or len(device) > 128 or any(ord(c) < 32 for c in device):
            raise ValueError('A bounded device identity is required.')
        return ['sign-out'] + (['--device', device] if device else []), 120, None
    if operation == 'profile' and values and set(values) <= {'name', 'email', 'phone', 'discoverable_by_phone'}:
        for key, value in values.items():
            if key == 'discoverable_by_phone':
                if type(value) is not bool: raise ValueError('An explicit discovery switch is required.')
            elif not isinstance(value, str) or len(value) > 256 or any(ord(c) < 32 for c in value):
                raise ValueError('A bounded profile value is required.')
        return ['profile', 'set', '--stdin', '--json'], 60, json.dumps(values)
    if operation == 'connect' and set(values) in ({'code', 'name'}, {'code', 'name', 'asks'}):
        import re
        if (not isinstance(values['code'], str) or not re.fullmatch('[A-Z0-9-]{4,128}', values['code'])
                or not isinstance(values['name'], str) or not 1 <= len(values['name']) <= 60
                or any(ord(c) < 32 for c in values['name'])):
            raise ValueError('A bounded enrollment code and device name are required.')
        if values.get('asks', True) is not True: raise ValueError('A page that asks says so.')
        # Submitting a new one-time code explicitly replaces the saved device
        # registration. The CLI retains its idempotent default for other users.
        return ['enrol', '--hub', 'https://hub.simplyluma.com', '--code', values['code'], '--name', values['name'], '--force',
                *(['--asks'] if 'asks' in values else [])], 60, None
    raise ValueError('That Connect operation is unavailable.')
