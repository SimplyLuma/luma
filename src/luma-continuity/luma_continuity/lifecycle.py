"""One-shot account recovery driven by native lifecycle events.

No wake locks, transport watchdog or credential replay. Authorization lease
refresh remains required until the server supports revocation events. Timers
belong to this owner and are cancelled while asleep, offline, locked, or quiet
(nobody at the screen and nothing using the lease): the lease then runs out.
"""
import random
import time


RETRY_MAX=300          # seconds between tries while the server doesn't answer
RETRY_AFTER_MAX=3600   # the longest pause the server can ask for


class Recovery:
    def __init__(self, run, *, later, cancel, now=time.time, monotonic=time.monotonic, jitter=random.uniform):
        self.run,self.later,self.cancel,self.now,self.jitter=run,later,cancel,now,jitter
        self.monotonic=monotonic
        self.online=True;self.awake=True;self.quiet=False;self.closed=False
        self.timer=None;self.attempt=0;self.pending=False;self.running=False

    def _cancel(self):
        if self.timer is not None:self.cancel(self.timer);self.timer=None

    def _open(self):return self.online and self.awake and not self.quiet and not self.closed

    def environment(self, *, online=None, awake=None):
        if online is not None:self.online=bool(online)
        if awake is not None:self.awake=bool(awake)
        self._cancel()
        if self.online and self.awake:self.request()

    def set_quiet(self, quiet, state):
        """Stop renewing, or go on: at once, or in time for a lease that still holds."""
        quiet=bool(quiet)
        if quiet==self.quiet:return
        self.quiet=quiet
        if quiet:self._cancel();return
        if not self._open() or self.running:return
        wait=self._lease_wait(state)
        if wait is None:self.request()
        else:self._cancel();self._arm(wait)

    def request(self):
        if self.closed:return
        self._cancel();self.attempt=0
        if not self._open():return
        if self.running:self.pending=True;return
        self._arm(0.05)

    def _lease_wait(self, state):
        """Seconds until the lease in ``state`` has to be renewed; None when it holds no lease."""
        if state.get('service_status')!='ready' or state.get('stale'):return None
        deadline=state.get('valid_until')
        if not isinstance(deadline,(int,float)):return None
        remaining=deadline-self.now()
        if isinstance(state.get('lease_deadline_monotonic'),(int,float)):
            remaining=min(remaining,state['lease_deadline_monotonic']-self.monotonic())
        # Leave room for a full refresh round trip, including token
        # rotation. The lease owner revokes live call channels at the
        # deadline, so a refresh that finishes late is a teardown.
        return max(1,(remaining-3)*self.jitter(.92,1))

    def _arm(self, delay):
        if not self._open():return
        def fire():
            self.timer=None
            if not self._open():return False
            self.running=True
            if self.run() is False:
                self.running=False;self.pending=True
            return False
        self.timer=self.later(delay,fire)

    def completed(self, state):
        self.running=False
        if self.closed:return
        self._cancel()
        if not self._open():return
        if self.pending:
            self.pending=False;self.request();return
        if state.get('account_status') in {'locked','reauth_required'}:return
        if state.get('account_status')=='signed_out' and not state.get('stale'):return
        if state.get('service_status')=='ready' and not state.get('stale'):
            self.attempt=0
            # The account owner supplies a bounded authorization lease. Refresh
            # at its expiry rather than waking every few seconds while idle.
            wait=self._lease_wait(state)
            if wait is not None:self._arm(wait)
        else:
            # Keep trying, less and less often, so a server recovery on an
            # unchanged network does not require a manual nudge. The wide
            # jitter spreads the computers that lost the server together.
            delay=min(RETRY_MAX,2**(self.attempt+1))*self.jitter(.5,1)
            asked=state.get('retry_after')
            if type(asked) in (int,float) and asked>0:
                delay=max(delay,min(RETRY_AFTER_MAX,asked)*self.jitter(1,1.25))
            self.attempt=min(8,self.attempt+1);self._arm(delay)

    def close(self):
        self.closed=True;self.pending=False;self._cancel()
