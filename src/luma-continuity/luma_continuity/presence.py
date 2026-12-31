"""Whether nobody is at this computer: the session is locked and its screen is off.

Both facts have a signal, so nothing here polls. The lock is logind's
LockedHint of the user's display session (GNOME Shell, Phosh and KDE set it);
the screen is PowerSaveMode of org.gnome.Mutter.DisplayConfig, which Phosh
also serves. A fact that can't be read counts as "somebody is here", so a
desktop without it keeps today's behaviour.
"""
LOGIN1='org.freedesktop.login1'
SESSION=LOGIN1+'.Session'
PROPERTIES='org.freedesktop.DBus.Properties'
DISPLAY='org.gnome.Mutter.DisplayConfig'
DISPLAY_PATH='/org/gnome/Mutter/DisplayConfig'


class Presence:
    def __init__(self,session_bus,system_bus,changed,*,Gio,GLib):
        self.Gio,self.GLib,self.changed=Gio,GLib,changed
        self.session_bus,self.system_bus=session_bus,system_bus
        self.locked=None;self.screen_off=None;self.away=False;self.closed=False
        self.session=None;self.asking=False
        flags=Gio.DBusSignalFlags.NONE
        self.subscriptions=[
            (system_bus,system_bus.signal_subscribe(LOGIN1,PROPERTIES,'PropertiesChanged',None,SESSION,flags,self._session_changed)),
            (session_bus,session_bus.signal_subscribe(DISPLAY,PROPERTIES,'PropertiesChanged',DISPLAY_PATH,DISPLAY,flags,self._display_changed)),
            # A display server that is gone or restarted says nothing about its screen.
            (session_bus,session_bus.signal_subscribe('org.freedesktop.DBus','org.freedesktop.DBus','NameOwnerChanged',
                '/org/freedesktop/DBus',DISPLAY,flags,lambda *_:self._ask_screen()))]
        self._ask_session();self._ask_screen()

    def _get(self,bus,name,path,interface,prop,done):
        def received(source,result):
            if self.closed:return
            try:value=source.call_finish(result).unpack()[0]
            except (self.GLib.Error,TypeError,ValueError):value=None
            done(value)
        # Never start a service only to ask whether anybody is there.
        bus.call(name,path,PROPERTIES,'Get',self.GLib.Variant('(ss)',(interface,prop)),None,
                 self.Gio.DBusCallFlags.NO_AUTO_START,3000,None,received)

    def _ask_session(self):
        if self.asking:return
        self.asking=True
        def display(value):
            self.asking=False
            path=value[1] if isinstance(value,tuple) and len(value)==2 else None
            self.session=path if path and path!='/' else None
            if self.session is None:self._set(locked=None)
            else:self._get(self.system_bus,LOGIN1,self.session,SESSION,'LockedHint',lambda hint:self._set(locked=hint))
        self._get(self.system_bus,LOGIN1,'/org/freedesktop/login1/user/self',LOGIN1+'.User','Display',display)

    def _ask_screen(self):
        self._set(screen_off=None)
        self._get(self.session_bus,DISPLAY,DISPLAY_PATH,DISPLAY,'PowerSaveMode',lambda mode:self._set(screen_off=self._off(mode)))

    @staticmethod
    def _off(mode):
        # 0 on, 1 standby, 2 suspend, 3 off, -1 not known
        return mode in (1,2,3) if type(mode) is int else None

    def _session_changed(self,_bus,_sender,path,_interface,_signal,parameters,*_):
        _name,changed,_gone=parameters.unpack()
        if self.closed or 'LockedHint' not in changed:return
        # Another session of the same person, or the first news of this one.
        if path!=self.session:self._ask_session()
        else:self._set(locked=changed['LockedHint'])

    def _display_changed(self,_bus,_sender,_path,_interface,_signal,parameters,*_):
        _name,changed,gone=parameters.unpack()
        if self.closed:return
        if 'PowerSaveMode' in changed:self._set(screen_off=self._off(changed['PowerSaveMode']))
        elif 'PowerSaveMode' in gone:self._ask_screen()

    def _set(self,**facts):
        for name,value in facts.items():setattr(self,name,value)
        away=self.locked is True and self.screen_off is True
        if self.closed or away==self.away:return
        self.away=away;self.changed(away)

    def close(self):
        self.closed=True
        for bus,subscription in self.subscriptions:bus.signal_unsubscribe(subscription)
        self.subscriptions=[]
