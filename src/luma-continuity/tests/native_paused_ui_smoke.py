"""What isn't syncing because of its account, in the real window: on the Overview, on the plain places of an account
without Connect Sync, and where a click on the notification opens. Synthetic state, a private bus, no daemon."""
import time
from types import SimpleNamespace
import gi
gi.require_version('Gtk','4.0');gi.require_version('Adw','1')
from gi.repository import Adw, Gio, GLib, Gtk

Gio.DBusProxy.new_for_bus=staticmethod(lambda *a,**k:None)
from luma_continuity import application as A, cloud_sync

REPORT={}
cloud_sync.CloudSync.available=property(lambda self:True)
cloud_sync.CloudSync.status=lambda self,got:got(REPORT or None,'' if REPORT else 'Offline')
A.ConnectWindow._ov_start=lambda self:setattr(self,'ov_bus',None)
context=GLib.MainContext.default()
NOW=time.time()
DEVICE={'device':'d','name':'Laptop','class':'computer','form':'laptop','this_device':True,'last_seen':NOW,'online':True}
OVERVIEW={'state':{'state':'idle','member':True,'last_sync':NOW,'recovery':{'saved_at':NOW},'enabled':True},'devices':[DEVICE],
    'categories':[{'id':'notes','group':'things','group_name':'Your things','name':'Notes','owner_app':None,'engine':'prairie','enabled':True,
        'state':'ok','last_success_at':NOW,'item_count':3,'waiting_count':None,'problem':None,'devices':{'d':'ok'}}],
    'storage':{'used':0,'quota':0,'kinds':[]},'progress':{'items':[]}}

def pump(seconds=.3):
    until=time.monotonic()+seconds
    while time.monotonic()<until:
        while context.pending():context.iteration(False)
        time.sleep(.003)
def descendants(widget):
    yield widget
    child=widget.get_first_child()
    while child:
        yield from descendants(child);child=child.get_next_sibling()
def report(reason='owner-unknown',synced=None,**more):
    held=[{'id':i,'name':n,'enabled':True,'held_reason':reason,'local_count':12,'last_success_at':synced,**more}
        for i,n in (('notes','Notes'),('contacts','Contacts'),('calendar','Calendar'))]
    return {'signed_in':True,'reachable':True,'account':{'name':'Alex'},'device':{'id':'d'},'devices':[{'id':'d','name':'Laptop'}],
        'library_question':{'account':'0'*64,'device':'d'},
        'services':[*held,{'id':'photos','name':'Photos','enabled':True,'last_success_at':NOW,'item_count':90}]}
def rows(window):
    return {w.get_title():w for w in descendants(window.content_bin.get_child()) if isinstance(w,Adw.ActionRow)}
def words(window):
    return [w.get_label() for w in descendants(window.content_bin.get_child()) if isinstance(w,Gtk.Label) and w.get_mapped()]
def click(bus):
    """What the shell sends for a click on the notification (prairie_apps/connect_notice.py)."""
    answers=[]
    bus.call('org.projectluma.Connect','/org/projectluma/Connect','org.freedesktop.Application','ActivateAction',
        GLib.Variant('(sava{sv})',('paused',[],{})),None,Gio.DBusCallFlags.NONE,5000,None,lambda b,r:answers.append(b.call_finish(r)))
    pump(.6);assert answers

def window_of(app,width=940):
    window=app.props.active_window;window.set_default_size(width,700);pump();return window

if not GLib.getenv('DBUS_SESSION_BUS_ADDRESS'):raise SystemExit('needs a private bus')
app=A.ConnectApplication();app.set_flags(Gio.ApplicationFlags.IS_SERVICE);assert app.register(None) and not app.get_is_remote()
bus=Gio.bus_get_sync(Gio.BusType.SESSION,None)

# Not running, the account not told yet: it opens, and goes there as soon as it is.
click(bus);window=window_of(app)
assert window is not None and window.shape is None,window.shape
REPORT.update(report());window._refresh_cloud();pump()
assert window.panel=='sync',window.panel
shown=rows(window);row=shown['Notes, contacts and calendars are paused']
assert row.get_subtitle()=='Luma can’t tell which account they belong to.'
assert 'Needs a look' in words(window)
assert row.compute_bounds(window)[1].get_y()<shown['Notes'].compute_bounds(window)[1].get_y()
assert [shown[n].get_subtitle() for n in ('Notes','Contacts','Calendar')]==['Paused on this device']*3
assert 'Synced' in shown['Photos'].get_subtitle()
assert window.sidebar_shape[0][2]==('count',1),window.sidebar_shape

# Elsewhere in the plain places.
window.select_panel('account');pump()
assert rows(window)['Syncing'].get_subtitle()=='4 of 4 on · 3 paused'

# Running, on another page: there again, and to the Overview once this account turns out to have one.
window.select_panel('phones');click(bus);assert window.panel=='sync' and app.props.active_window is window
window.ov=OVERVIEW;window._update();pump()
assert window.panel=='home' and 'Needs a look' in words(window) and 'Notes, contacts and calendars are paused' in words(window)
window.ov_go('account');click(bus);assert window.panel=='home'

# The other reason, at a phone's width: nothing wider than the page.
window.ov=None;REPORT.clear();REPORT.update(report('other-account'))
window.close();pump()
A.AppContext=SimpleNamespace(from_environment=lambda:SimpleNamespace(presentation=A.PresentationMode.FULLSCREEN))
click(bus);window=window_of(app,360);pump(.5)
assert window.compact and window.panel=='sync',(window.compact,window.panel)
row=rows(window)['These notes, contacts and calendars belong to another Luma account']
assert row.get_subtitle()=='They stay on this computer and don’t sync. Sign in to that account again to sync them.'
assert window.back_button.get_visible() and row.compute_bounds(window)[1].get_x()+row.get_width()<=window.get_width()<=361,window.get_width()
back=window.back_button.compute_bounds(window)[1]
assert all(w.compute_bounds(window)[1].get_y()>=back.get_y()+back.get_height() for w in descendants(window.content_bin.get_child())
    if isinstance(w,(Gtk.Label,Gtk.Button)) and w.get_mapped()),'Back covers the page'
for label in (w for w in descendants(row) if isinstance(w,Gtk.Label) and w.get_mapped()):
    assert not label.get_layout().is_ellipsized(),label.get_label()

# Its question: opens by itself, then from the row, and after Keep from each paused service's own line.
ANSWERS=[]
cloud_sync.CloudSync.answer=lambda self,choice,shown,services,done:(ANSWERS.append((choice,services)),done(None))
REPORT.clear();REPORT.update(report(answers=True));window._refresh_cloud();pump()
def closes(response):
    dialog=window.paused_dialog;assert dialog is not None and dialog.get_heading()=='Sync what’s on this computer?'
    next(w for w in descendants(dialog) if isinstance(w,Gtk.Button) and w.get_label()==response).emit('clicked')
    pump(.5);assert window.paused_dialog is None
REPORT.update(report(answers=True,answer='keep'))
closes('Keep Them Here');assert ANSWERS==[('keep',['calendar','contacts','notes'])]
assert 'Needs a look' not in words(window) and window.sidebar_shape[0][2]==('count',0)
REPORT.update(report(answers=True));window.paused_offered=(REPORT['library_question']['account'],None,('calendar','contacts','notes'));window._refresh_cloud();pump()
assert window.paused_dialog is None
choose=next(w for w in descendants(rows(window)['Notes, contacts and calendars are paused']) if isinstance(w,Gtk.Button))
assert choose.get_label()=='Choose…';choose.emit('clicked');pump()
REPORT.update(report(answers=True,answer='keep'));closes('Sync Them');assert ANSWERS[-1][0]=='adopt'
shown=rows(window);shown['Photos'].emit('activated');assert window.paused_dialog is None
assert shown['Contacts'].get_subtitle()=='Paused on this device' and shown['Contacts'].get_activatable_widget() is None
shown['Contacts'].activate();pump();closes('Keep Them Here')

# Nothing paused: nothing added.
REPORT.clear();REPORT.update(report(None,NOW));window._refresh_cloud();pump()
assert 'Needs a look' not in words(window) and window.sidebar_shape[0][2]==('count',0)
print('paused places: passed')
