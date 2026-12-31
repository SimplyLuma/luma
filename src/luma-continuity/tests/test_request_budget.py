"""What a signed-in computer asks the Hub over a day, and how fast access ends.

The real account model and lease timer run on a simulated clock against a
counting server, so a whole day takes a moment and no network.
"""
import heapq
import random
from types import SimpleNamespace
import unittest

from luma_continuity.account import AccountConfig,AccountError,AccountModel,authorization_current
from luma_continuity.lifecycle import Recovery

DAY=86400
ROUTES=('profile','sync','usage','sessions','security')


class Clock:
    def __init__(self):self.time=0.0;self.queue=[];self.serial=0;self.cancelled=set()
    def now(self):return self.time
    def later(self,delay,callback):
        self.serial+=1;heapq.heappush(self.queue,(self.time+delay,self.serial,callback));return self.serial
    def cancel(self,key):self.cancelled.add(key)
    def run(self,until):
        while self.queue and self.queue[0][0]<=until:
            self.time,key,callback=heapq.heappop(self.queue)
            if key not in self.cancelled:callback()
        self.time=until


class Hub:
    def __init__(self,clock):
        self.clock=clock;self.down=False;self.revoked=set();self.requests=[];self.retry_after=None
    def count(self,path,device=None):
        return sum(row[2].startswith(path) and device in (None,row[1]) for row in self.requests)


class Computer:
    def __init__(self,hub,name,seed):
        self.hub,self.name=hub,name;clock=hub.clock;chance=random.Random(seed)
        self.token={'access_token':name};self.ended=None;computer=self
        class Tokens:
            def get(_):return computer.token
            def clear(_):computer.token=None
        class API:
            config=AccountConfig('https://identity.example.test','https://api.example.test','native-test')
            def request(_,method,path,token,body=None):
                hub.requests.append((clock.time,name,path))
                if hub.down:raise AccountError('rate_limited',429,hub.retry_after) if hub.retry_after else AccountError('service_unavailable')
                if name in hub.revoked:raise AccountError('signed_out',401)
                if path=='/v1/me':
                    return dict(issuer=API.config.issuer,subject='fixture',account_id='1',session_id=name)
                return {'items':[]}
        self.model=AccountModel(API(),Tokens(),pause_account=self.pause,now=clock.now,monotonic=clock.now,jitter=chance.uniform)
        self.recovery=Recovery(self.work,later=clock.later,cancel=clock.cancel,now=clock.now,monotonic=clock.now,jitter=chance.uniform)
        self.recovery.request()
    def pause(self):
        if self.ended is None:self.ended=self.hub.clock.time
    def work(self):
        self.recovery.running=True
        self.recovery.completed(self.model.renew_lease());return True
    def allowed(self):
        clock=self.hub.clock
        return authorization_current(self.model.state,now=clock.time,monotonic=clock.time)


class RequestBudgetTests(unittest.TestCase):
    def setUp(self):self.clock=Clock();self.hub=Hub(self.clock);self.computer=Computer(self.hub,'one',1)

    def test_awake_all_day(self):
        self.clock.run(DAY)
        me,views=self.hub.count('/v1/me'),self.hub.count('/v1/account/')
        self.assertTrue(DAY/12<=me<=DAY/11,me)
        self.assertTrue(5*DAY/(900*1.2)-10<=views<=5*(DAY/900+1),views)
        self.assertLess(me+views,8400)  # six requests every 12 s were 43200
        for route in ROUTES:self.assertEqual(self.hub.count('/v1/account/'+route),views//5)

    def test_the_lease_never_lapses_while_awake(self):
        self.clock.run(1);gaps=0
        for second in range(2,7200):
            self.clock.run(second);gaps+=not self.computer.allowed()
        self.assertEqual(gaps,0)

    def test_nothing_while_asleep_offline_or_nobody_is_there(self):
        away=lambda quiet:self.computer.recovery.set_quiet(quiet,self.computer.model.state)
        environment=self.computer.recovery.environment
        for stop,resume in ((lambda:environment(awake=False),lambda:environment(awake=True)),
                            (lambda:environment(online=False),lambda:environment(online=True)),
                            (lambda:away(True),lambda:away(False))):
            self.clock.run(self.clock.time+60);self.assertTrue(self.computer.allowed())
            stop();before=len(self.hub.requests);start=self.clock.time
            self.clock.run(start+15.01);self.assertFalse(self.computer.allowed())
            self.clock.run(start+DAY);self.assertEqual(len(self.hub.requests),before)
            resume();self.clock.run(self.clock.time+1);self.assertTrue(self.computer.allowed())
            self.assertEqual(len(self.hub.requests),before+6)  # a day old: the views are read again too

    def test_a_glance_at_the_lock_screen_keeps_a_lease_that_still_holds(self):
        self.clock.run(5);before=len(self.hub.requests)
        for _ in range(20):
            self.computer.recovery.set_quiet(True,self.computer.model.state)
            self.computer.recovery.set_quiet(False,self.computer.model.state)
        self.assertEqual(len(self.hub.requests),before)
        self.clock.run(13);self.assertEqual(len(self.hub.requests),before+1);self.assertTrue(self.computer.allowed())

    def test_a_server_down_all_day_is_asked_less_and_less(self):
        self.hub.down=True;self.clock.run(DAY)
        self.assertLess(len(self.hub.requests),DAY/150+12)
        times=[row[0] for row in self.hub.requests]
        self.assertTrue(all(b-a<=300 for a,b in zip(times,times[1:])))
        self.hub.down=False;self.clock.run(DAY+301);self.assertTrue(self.computer.allowed())

    def test_the_pause_the_server_asks_for_is_kept(self):
        self.hub.down=True;self.hub.retry_after=600;self.clock.run(3600)
        times=[row[0] for row in self.hub.requests]
        self.assertTrue(all(b-a>=600 for a,b in zip(times,times[1:])));self.assertLessEqual(len(times),6)

    def test_two_devices_are_two_and_a_returning_server_meets_them_spread_out(self):
        others=[Computer(self.hub,f'other-{n}',n+2) for n in range(1)];self.clock.run(DAY)
        for name in ('one','other-0'):self.assertLess(self.hub.count('/',name),8400)
        others+=[Computer(self.hub,f'more-{n}',n+100) for n in range(98)]
        self.clock.run(DAY+600);self.hub.down=True;self.clock.run(DAY+2400);self.hub.down=False
        self.clock.run(DAY+2701);self.assertTrue(all(row.allowed() for row in [self.computer,*others]))
        back=[row for row in self.hub.requests if row[0]>DAY+2400 and row[2]=='/v1/me']
        first={}
        for time,name,_path in back:first.setdefault(name,int(time))
        busiest=max(list(first.values()).count(second) for second in set(first.values()))
        self.assertEqual(len(first),100);self.assertLess(busiest,8)

    def test_ended_session_loses_access_within_one_lease_interval(self):
        # The same bound as when every renewal also read the five views:
        # noticed at the next renewal, at most 12 s later.
        for n in range(300):
            clock=Clock();hub=Hub(clock);one=Computer(hub,'one',n);two=Computer(hub,'two',n+1000)
            revoked=60+n*3.7;clock.run(revoked);self.assertTrue(one.allowed() and two.allowed())
            hub.revoked.add('one');clock.run(revoked+12.01)
            self.assertFalse(one.allowed());self.assertIsNotNone(one.ended);self.assertLessEqual(one.ended-revoked,12.01)
            self.assertTrue(two.allowed())
            with self.assertRaises(AccountError):one.model.authority_token()

    def test_ended_session_loses_access_without_the_server_or_the_timer(self):
        for hide in (lambda:setattr(self.hub,'down',True),
                     lambda:self.computer.recovery.set_quiet(True,self.computer.model.state)):
            self.clock.run(self.clock.time+400);self.assertTrue(self.computer.allowed());hide()
            start=self.clock.time;self.clock.run(start+15.01);self.assertFalse(self.computer.allowed())
            self.hub.down=False;self.clock.run(start+DAY)

    def test_ended_session_is_never_extended_by_views_held(self):
        self.clock.run(30);self.hub.revoked.add('one')
        state=self.computer.model.renew_lease()
        self.assertTrue(state['stale']);self.assertEqual(state['account_failure']['stage'],'account_identity')

    def test_views_are_read_when_asked_and_for_another_session(self):
        self.clock.run(30);before=self.hub.count('/v1/account/')
        self.computer.model.renew_lease();self.assertEqual(self.hub.count('/v1/account/'),before)
        self.computer.model.refresh();self.assertEqual(self.hub.count('/v1/account/'),before+5)
        request=self.computer.model.api.request
        self.computer.model.api.request=lambda method,path,*args:(dict(request(method,path,*args),session_id='new')
                                                                  if path=='/v1/me' else request(method,path,*args))
        self.computer.model.renew_lease();self.assertEqual(self.hub.count('/v1/account/'),before+10)


class DaemonTests(unittest.TestCase):
    def setUp(self):
        from luma_continuity.daemon import Daemon
        self.d=d=Daemon.__new__(Daemon);self.quiet=[];self.work=[];self.age=600
        d.closed=False;d.enabled=True;d.awake=True;d.online=True;d.latest={};d.presence=object()
        d.relay_runtime=None;d.calls=SimpleNamespace(relay=None);d._account_readers=set()
        d.recovery=SimpleNamespace(set_quiet=lambda quiet,_state:self.quiet.append(quiet))
        d.model=SimpleNamespace(details_age=lambda:self.age,refresh='views')
        d._schedule=self.work.append

    def test_a_phone_in_a_pocket_keeps_its_lease_for_a_paired_computer(self):
        self.d._presence_changed(True);self.d.latest={'message_devices':[{'peer':'x'}]};self.d._presence_changed(True)
        self.d.latest={};self.d.calls.relay=object();self.d._presence_changed(True)
        self.d.enabled=False;self.d._presence_changed(True);self.d._presence_changed(False)
        self.assertEqual(self.quiet,[True,False,False,True,False])

    def test_views_are_read_once_for_each_client_that_opens_them(self):
        for _ in range(50):self.d._account_opened(':1.7')
        self.assertEqual(self.work,['views'])
        self.age=30;self.d._account_opened(':1.8');self.age=600;self.d._account_opened(':1.8')
        self.assertEqual(self.work,['views'])
        self.d._connect_listeners=set();self.d._client_gone(':1.7');self.d._account_opened(':1.7')
        self.assertEqual(self.work,['views','views'])


class PresenceTests(unittest.TestCase):
    def setUp(self):
        from luma_continuity.presence import Presence
        test=self;self.away=[];self.facts={'Display':('2','/session/2'),'LockedHint':False,'PowerSaveMode':0}
        class Bus:
            def __init__(self):self.handlers=[];self.gone=[]
            def signal_subscribe(self,*args):self.handlers.append(args);return len(self.handlers)
            def signal_unsubscribe(self,key):self.gone.append(key)
            def call(self,_name,_path,_iface,_method,arguments,*rest):
                fact=test.facts[arguments[1]];rest[-1](self,fact)
            def call_finish(self,fact):
                if fact is None:raise RuntimeError
                return SimpleNamespace(unpack=lambda:(fact,))
        self.session,self.system=Bus(),Bus()
        Gio=SimpleNamespace(DBusSignalFlags=SimpleNamespace(NONE=0),DBusCallFlags=SimpleNamespace(NO_AUTO_START=2))
        GLib=SimpleNamespace(Error=RuntimeError,Variant=lambda _type,value:value)
        self.make=lambda:Presence(self.session,self.system,self.away.append,Gio=Gio,GLib=GLib)
    def say(self,bus,handler,path='',changed=None,gone=()):
        bus.handlers[handler][-1](bus,'',path,'','',SimpleNamespace(unpack=lambda:('',changed or {},gone)))

    def test_away_only_when_locked_with_the_screen_off(self):
        presence=self.make();self.say(self.system,0,'/session/2',{'LockedHint':True});self.assertEqual(self.away,[])
        self.say(self.session,0,changed={'PowerSaveMode':3});self.assertEqual(self.away,[True])
        self.say(self.session,0,changed={'PowerSaveMode':0});self.say(self.session,0,changed={'PowerSaveMode':3})
        self.say(self.system,0,'/session/2',{'LockedHint':False});self.assertEqual(self.away,[True,False,True,False])
        presence.close();self.assertEqual((self.system.gone,self.session.gone),([1],[1,2]))

    def test_unknown_counts_as_somebody_there(self):
        for missing in ('Display','LockedHint','PowerSaveMode'):
            self.facts={'Display':('2','/session/2'),'LockedHint':True,'PowerSaveMode':3,missing:None}
            self.make()
        self.facts={'Display':('2','/session/2'),'LockedHint':True,'PowerSaveMode':-1};self.make()
        self.assertEqual(self.away,[])
        self.facts['PowerSaveMode']=3;self.make();self.assertEqual(self.away,[True])
        self.say(self.session,-1);self.assertEqual(self.away,[True,False,True])  # asked again when the display server restarts


if __name__=='__main__':unittest.main()
