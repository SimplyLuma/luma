"""What Luma Connect says about an account, without any toolkit.

Kept apart from the window so the words and the change detection can be
tested where no display exists.
"""
from gi.repository import Gio,GLib

# Fields that change on every refresh without anything visible changing.
VOLATILE=frozenset({'generation','observed_at','valid_until','lease_deadline_monotonic'})


def _uses_24_hour():
    try:
        source=Gio.SettingsSchemaSource.get_default()
        schema=source.lookup('org.gnome.desktop.interface',True) if source else None
        if schema and schema.has_key('clock-format'):
            return Gio.Settings.new('org.gnome.desktop.interface').get_string('clock-format')=='24h'
    except GLib.Error:
        pass
    return False

def when_text(value,*,prefix=''):
    """'Today, 8:45 PM' / 'Yesterday, 09:10' / 'Sep 3, 8:45 PM'."""
    if not isinstance(value,(int,float)) or isinstance(value,bool) or value<=0:return 'Not yet'
    moment=GLib.DateTime.new_from_unix_local(int(value))
    if moment is None:return 'Not yet'
    now=GLib.DateTime.new_now_local()
    clock=moment.format('%H:%M' if _uses_24_hour() else '%-l:%M %p')
    days=(GLib.DateTime.new_local(now.get_year(),now.get_month(),now.get_day_of_month(),0,0,0).to_unix()
          -GLib.DateTime.new_local(moment.get_year(),moment.get_month(),moment.get_day_of_month(),0,0,0).to_unix())//86400
    if days==0:return f'{prefix}{clock}' if prefix else f'Today, {clock}'
    day='Yesterday' if days==1 else moment.format('%b %-d' if moment.get_year()==now.get_year() else '%b %-d, %Y')
    return f'{prefix}{day}, {clock}'

COUNT_WORDS={'notes':('note','notes'),'contacts':('contact','contacts'),'photos':('photo','photos'),
    'world-clocks':('city','cities'),'weather-places':('place','places'),'tide-sources':('server','servers'),
    'calendar':('calendar','calendars'),'leaf-books':('book','books'),'messages':('message','messages'),'calls':('call','calls')}

PAUSED='Paused on this device'     # as connect_overview.category_line says it

def paused_services(services):
    """Those that are on and don't sync because of whose things they hold."""
    return [item for item in services or [] if item.get('enabled') and item.get('held_reason')]

def not_synced_text(services):
    """For an account nothing has synced with yet."""
    on=[item for item in services or [] if item.get('enabled')]
    return PAUSED if on and len(paused_services(on))==len(on) else 'Waiting for the first sync'

def service_subtitle(item):
    if not item.get('enabled'):return 'Off'
    if item.get('held_reason'):return PAUSED
    said=item.get('notice') or {}
    if said.get('text') and not said.get('look'):return said['text']       # on its way: how far
    parts=[]
    if item.get('last_success_at'):parts.append(when_text(item['last_success_at'],prefix='Synced '))
    else:parts.append('Waiting for the first sync')
    count=item.get('item_count')
    if isinstance(count,int) and count>0 and item['id'] in COUNT_WORDS and item['id']!='calendar':
        single,plural=COUNT_WORDS[item['id']];parts.append(f'{count} {single if count==1 else plural}')
    return ' · '.join(parts)

# ── Things that aren't syncing because of whose they are ────────────────────
KINDS={'notes':('note','notes'),'contacts':('contact','contacts'),'calendar':('calendar','calendars'),
    'photos':('photo','photos'),'world-clocks':('clock','clocks'),'weather-places':('weather place','weather places'),
    'leaf-books':('book','books'),'tide-sources':('music server','music servers'),
    'messages':('message','messages'),'calls':('call','calls'),
    # What luma-connect-syncd syncs (held_types).
    'apps':('app','apps'),'app_data':('app’s data','apps’ files'),'sign_ins':('app sign-in','app sign-ins'),
    'passwords':('password','passwords'),'wifi':('Wi-Fi network','Wi-Fi networks'),'settings':('setting','settings'),
    'continue':('open item','open items')}
SECRETS=('passwords','wifi','sign_ins')     # asked about on their own, never with the rest (luma_connect_sync.device_data)
WITHHELD={'calendar':('event','events')}     # counted one by one, not as a library

def held_types(state):
    """What luma-connect-syncd holds (GetState ``held``: {type: {held_reason, local_count}}), as rows like a service's."""
    held=state.get('held') if isinstance(state,dict) else None
    return [{**row,'id':kind} for kind,row in held.items() if isinstance(row,dict) and kind in KINDS] if isinstance(held,dict) else []

def held_things(services,reason='owner-unknown'):
    """(words, one) for what isn't syncing for ``reason``: "notes, contacts and calendars". "checking" is also every
    reason this version doesn't know, and it counts an empty library too: that one is waiting to be filled."""
    def mine(item):
        said=item.get('held_reason')
        if reason=='checking':return bool(said) and said not in ('owner-unknown','other-account','changed-meanwhile','too-many')
        return said==reason and item.get('local_count')!=0
    held=[item for item in services or [] if isinstance(item,dict) and item.get('id') in KINDS and mine(item)]
    one=len(held)==1 and held[0].get('local_count')==1
    words=[KINDS[item['id']][0 if one else 1] for item in held]
    return (' and '.join([', '.join(words[:-1]),words[-1]]) if len(words)>1 else ''.join(words)),one

def answerable(services,unanswered=False,secrets=None):
    """What a question can be asked about: this host takes an answer for it. ``unanswered``: and has none yet.
    ``secrets``: True is what the question about SECRETS is for, False the other one."""
    return [item for item in services or [] if isinstance(item,dict) and item.get('held_reason')=='owner-unknown'
        and item.get('answers') is True and not (unanswered and item.get('answer'))
        and secrets in (None,item.get('id') in SECRETS)]

def paused_question(services,name,device,later=False):
    """The question about them, or None: {title, body, keep, sync, services}. ``device``: "this computer"…
    ``services`` is what the answer is for; ``later``: it can be changed in Luma Connect."""
    services=answerable(services,secrets=False)
    words,one=held_things(services)
    if not words:return None
    whose=f'{name}’s account' if name else 'your account'
    if one:
        body=(f'Luma can’t tell which account this {words} belongs to, so it’s paused. '
              f'If it’s yours, Luma can sync it with {whose}.')
    else:
        body=(f'Luma can’t tell which account these {words} belong to, so they’re paused. '
              f'If they’re yours, Luma can sync them with {whose}.')
    if later:body+=' You can change this later in Luma Connect.'
    return {'title':f'Sync what’s on {device}?','body':body,
        'keep':'Keep It Here' if one else 'Keep Them Here','sync':'Sync It' if one else 'Sync Them',
        'services':sorted(item['id'] for item in services)}

def secrets_question(services,name,device,later=False):
    """The question about passwords, Wi-Fi networks and app sign-ins, as paused_question. It says where they go, and names
    every kind it is for, also one there is nothing of here: the account's don't come in before it is answered."""
    services=answerable(services,secrets=True)
    words,_one=held_things([{**item,'local_count':2} for item in services])
    if not words:return None
    whose=f'{name}’s account, the one signed in now,' if name else 'the account signed in now'
    body=(f'Luma can’t tell which account the {words} on {device} belong to, so they’re paused. '
          f'If you sync them, they go to {whose} and to all its devices.')
    if later and any(item['id']!='sign_ins' for item in services):body+=' If you keep them here, you can still sync them later.'
    return {'title':f'Sync {words}?','body':body,'keep':'Keep Them Here','sync':'Sync Them',
        'services':sorted(item['id'] for item in services)}

def photos_said(services):
    """What the host says about syncing photos (prairie_apps/connect_photo_files.py: text, ask, act), {} when nothing."""
    said=next((item.get('notice') for item in services or [] if isinstance(item,dict) and item.get('id')=='photos' and item.get('enabled')
               and not item.get('held_reason')),None)
    return said if isinstance(said,dict) and isinstance(said.get('text'),str) else {}

def start_question(report):
    """What a new account is asked once (status ``start_question``, prairie_apps/connect_start.py), or None: {title, body, on, later}."""
    if not isinstance((report or {}).get('start_question'),dict):return None
    return {'title':'Bring your things to your other devices?',
        'body':('Your notes, contacts, calendar, clocks, weather places, books and music servers can be on all your devices. '
                'They’re kept on Luma’s server for that, and aren’t end-to-end encrypted yet, so Luma could read them. '
                +('Photos are locked before they leave this device; Luma asks about them separately. ' if report['start_question'].get('photos_locked')
                  else 'Photos stay on this device until they are. ')+'You can change each of them later in Luma Connect.'),
        'on':'Bring Them','later':'Not Now'}

def held_rows(services,device,name=None):
    """Their rows under Needs a look, on the Overview and on the plain Syncing page (ConnectWindow._held_rows). ``device``: "this computer", "this phone"…
    ``name``: whose account is signed in.
    The notification about the first two names the same things (prairie_apps/connect_notice.py). ``withheld_count``: things of a
    service that syncs which are only here, because the account doesn't have them and nobody can tell whose they are."""
    def row(title,detail):return {'k':'wait','icon':'cloud-off','title':title,'detail':detail,'action':None,'do':None}
    def paused(words,one):return f"One {words} is paused" if one else f"{words[0].upper()}{words[1:]} are paused"
    out=[]
    def unknown(items,again='',**more):
        words,one=held_things(items)
        if not words:return
        detail=f"Luma can’t tell which account {'it belongs' if one else 'they belong'} to."
        if again:detail+=f" Remove {'it' if one else 'them'} in {again} and add {'it' if one else 'them'} again to sync {'it' if one else 'them'}."
        out.append({**row(paused(words,one),detail),**more})
    asked=[item.get('id') for item in answerable(services)]
    unknown(answerable(services,unanswered=True,secrets=False),action='Choose…',do=('paused',None))
    unknown(answerable(services,unanswered=True,secrets=True),action='Choose…',do=('paused','secrets'))
    # Not in the question: its row stays, whatever the answer was.
    rest=[item for item in services or [] if isinstance(item,dict) and item.get('id') not in asked]
    # ``reconnect``: the host knows that removing and adding them again there is enough. Signing out isn't.
    again=[item for item in rest if item.get('id')=='tide-sources' and item.get('reconnect') is True]
    unknown([item for item in rest if item not in again])
    unknown(again,again='Tide')
    words,one=held_things(services,'other-account')
    if words:
        out.append(row(f"This {words} belongs to another Luma account" if one else f"These {words} belong to another Luma account",
            f"It stays on {device} and doesn’t sync. Sign in to that account again to sync it." if one else
            f"They stay on {device} and don’t sync. Sign in to that account again to sync them."))
    words,one=held_things(services,'changed-meanwhile')
    if words:
        out.append(row(paused(words,one),
            f"{'It' if one else 'They'} may include changes made while another Luma account was signed in."))
    words,one=held_things(services,'too-many')
    if words:
        out.append(row(paused(words,one),
            f"There are more than 20,000 on {device}, or there and in your account together. Luma can’t sync that many yet."))
    words,one=held_things(services,'checking')
    if words:
        out.append(row(paused(words,one),
            'Luma is checking it against your account. It syncs again when that’s done.' if one else
            'Luma is checking them against your account. They sync again when that’s done.'))
    said=photos_said(services)
    if said.get('look'):
        ask,act=said.get('ask'),said.get('act')
        out.append({**row('Photos',said['text']),'action':'Choose…' if ask else act['label'] if act else None,
            'do':('photos',None) if ask or act else None})
    whose=f'{name}’s account' if name else 'your account'
    for item in services or []:
        count=item.get('withheld_count') if isinstance(item,dict) else None
        if item and item.get('id') in KINDS and not item.get('held_reason') and type(count) is int and count>0:
            one,many=WITHHELD.get(item['id'],KINDS[item['id']])
            out.append(row(f"1 {one} is only on {device}" if count==1 else f"{count:,} {many} are only on {device}",
                f"It isn’t in {whose}. Edit it to sync it." if count==1 else f"They aren’t in {whose}. Edit one to sync it."))
    return out

def stable(value):
    """A value with its per-refresh bookkeeping removed, for 'did anything visible change?'."""
    if isinstance(value,dict):return {k:stable(v) for k,v in value.items() if k not in VOLATILE}
    if isinstance(value,list):return [stable(v) for v in value]
    return value

def device_icon(name):
    lowered=(name or '').casefold()
    return 'luma-connect-phone-symbolic' if any(word in lowered for word in ('phone','pixel','fairphone','galaxy','android','fp6')) \
        else 'luma-connect-laptop-symbolic'

# ── The account profile ─────────────────────────────────────────────────────
# The hub decides what is verified. These words only ever repeat that, so an
# address or number a person typed never reads as verified here.

def format_phone(value):
    """'+14155550199' reads as '+1 415-555-0199'; other countries are shown as stored."""
    text=value if isinstance(value,str) else ''
    digits=text[2:]
    if text.startswith('+1') and len(digits)==10 and digits.isdigit():
        return f'+1 {digits[:3]}-{digits[3:6]}-{digits[6:]}'
    return text

def provider_name(profile):
    return ((profile or {}).get('sign_in') or {}).get('name') or 'your sign-in provider'

def profile_subtitles(profile):
    """What the Name, Email and Phone Number rows say under their titles."""
    profile=profile or {}
    email=profile.get('email')
    if email:
        email=f"{email} · {'Verified by '+(profile.get('email_verified_by') or provider_name(profile)) if profile.get('email_verified') else 'Not verified'}"
    phone=profile.get('phone')
    if phone:
        phone=f"{format_phone(phone)} · {'Verified' if profile.get('phone_verified') else 'Not verified'}"
    return {'name':profile.get('name') or 'No name','email':email or 'Not added','phone':phone or 'Not added'}

def discoverable_subtitle(profile):
    """The phone discoverability switch says exactly what it does today."""
    profile=profile or {}
    if not profile.get('phone'):return 'Add a phone number first.'
    verifiable=((profile.get('verification') or {}).get('phone'))
    if profile.get('phone_lookup')=='on':return 'People who have your number can find you in Messages.'
    if profile.get('discoverable_by_phone'):
        return 'On. It starts once your number is verified.' if verifiable else 'On. It starts once your number is verified, and Luma can’t verify numbers yet.'
    return 'People who have your number could find you in Messages, once it’s verified.'

def sign_in_subtitle(profile):
    name=provider_name(profile)
    if ((profile or {}).get('sign_in') or {}).get('manage_url'):
        return f'{name} · Your password and two-step verification are managed by {name}'
    return name
