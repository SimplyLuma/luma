# SPDX-License-Identifier: GPL-3.0-or-later
"""Every catalog reaches the widgets, and the day's range keeps both temperatures."""
import json
import locale
import os
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

root = tempfile.TemporaryDirectory()
os.environ['XDG_DATA_HOME'] = str(Path(root.name)/'data')
os.environ['XDG_CACHE_HOME'] = str(Path(root.name)/'cache')
# gettext ignores LANGUAGE in the C locale.
os.environ['LC_ALL'] = 'en_US.UTF-8'
locale.setlocale(locale.LC_ALL, '')
import gi
gi.require_version('LumaWidgets', '1.0')
from gi.repository import LumaWidgets

DOMAIN = 'luma-home-widgets'
PO = Path(__file__).resolve().parents[1]/'po'
SYMBOLS = ('clearsky_day', 'fair_day', 'partlycloudy_day', 'cloudy', 'fog', 'rain', 'sleet', 'snow',
           'rainandthunder', 'other')
places = Path(os.environ['XDG_DATA_HOME'])/'prairie/weather/places.json'
cache = Path(os.environ['XDG_CACHE_HOME'])/'prairie-weather/place.json'
places.parent.mkdir(parents=True)
cache.parent.mkdir(parents=True)


def snapshot():
    model = LumaWidgets.Model.new('org.gnome.Shell.CalendarServer')
    data = json.loads(model.dup_snapshot())
    model.run_dispose()
    return data


def texts(language):
    os.environ['LANGUAGE'] = language
    locale.bindtextdomain(DOMAIN, root.name)  # also drops the texts gettext already looked up
    places.unlink(missing_ok=True)
    empty = snapshot()
    found = [empty['weather'][key] for key in ('name', 'description', 'detail', 'unit')]
    found += [empty['calendar'][key] for key in ('name', 'description')]
    places.write_text(json.dumps({'places': [{'uid': 'place', 'name': 'City'}], 'preferences': {'units': 'metric'}}))
    for symbol in SYMBOLS:
        cache.write_text(json.dumps({'version': 1, 'place': {'uid': 'place'},
            'fetched_at': datetime.now(timezone.utc).isoformat(),
            'current': {'temperature_c': 20, 'symbol': symbol, 'high_c': 22, 'low_c': 12}}))
        found.append(snapshot()['weather']['description'])
    detail = snapshot()['weather']['detail']
    assert '22°' in detail and '12°' in detail, detail
    return found + [detail]


snapshot()
assert locale.bindtextdomain(DOMAIN, None) == os.environ['LUMA_WIDGETS_LOCALEDIR'], 'the installed catalogs are not used'
english = texts('en')
for language in (PO/'LINGUAS').read_text().splitlines():
    if language.startswith('#'):
        continue
    messages = Path(root.name)/language/'LC_MESSAGES'
    messages.mkdir(parents=True)
    subprocess.run(['msgfmt', '--check', '-o', messages/f'{DOMAIN}.mo', PO/f'{language}.po'], check=True)
    for before, after in zip(english, texts(language), strict=True):
        assert before != after, f'{language}: {before!r} is not translated'
    print(f'PASS {language}: widget text is translated')
