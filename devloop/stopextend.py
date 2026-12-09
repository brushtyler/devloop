"""The stop of the service waits for the turns running (#978).

A stop of the service (``systemctl stop`` or ``restart``, the maintenance, the pause) sends
``SIGTERM`` to the dispatcher alone (``KillMode=mixed``): ``devloop run`` starts no other tick and
waits for the actions running. systemd waits for it at most ``TimeoutStopSec`` of the unit, a
fixed value (4200 s, for ``agent_timeout_seconds = 3600``); with a longer limit of the turns it
would kill the loop while a turn is still within its own, and the result of the turn would be
lost.

``StopExtender`` asks systemd for more time while the loop stops: the signal handler of the loop
records the time of the request (``request``), and every ``INTERVAL_SECONDS`` after it the
extender sends ``EXTEND_TIMEOUT_USEC`` on the notification socket of the service
(``NOTIFY_SOCKET``, which systemd sets with ``NotifyAccess=main`` in the unit), up to the
*bound*: the farthest end of the turns running at the request (``AgentRunner.deadlines``, each
the start of the turn plus the limit it started with), plus ``STOP_MARGIN_SECONDS`` for the
dispatcher to collect the result of the turn. A turn started after the request (the retry of an
action already running, for one) never raises the bound: the stop waits for the turns it found,
not for those that follow, which end within the bound or are killed with the loop, as all turns
were before #978. The bound is never lowered while the loop stops, and never set beyond the
limit of a turn plus the margin: once it has passed, no more time is asked, and systemd stops
the service at the later of ``TimeoutStopSec`` and the bound. An extension never shortens
``TimeoutStopSec`` (systemd times out only past both).

Without ``NOTIFY_SOCKET`` (an unit without ``NotifyAccess``, or ``devloop run`` outside a
service) nothing is sent, and the log says it once; a failed send is logged once, and the stop
goes on as without the extension.

``python3 -m devloop.stopextend probe SECONDS`` is the controlled proof of the extension on the
host (``probe``, ``ops/host/migrate.md``, "L'arresto del servizio e i turni in corso (#978)").
"""

import argparse
import os
import signal
import socket
import sys
import threading
import time

# The time after the end of a turn for the dispatcher to collect its result: the margin of the
# unit's TimeoutStopSec (4200 s) over the default agent_timeout_seconds (3600 s).
STOP_MARGIN_SECONDS = 600
# How often the extender looks at the turns during a stop, and asks for more time.
INTERVAL_SECONDS = 10
# The time the probe asks for after the end of its simulated turn, for the exit of its process:
# without it the probe exits just after the time asked, and systemd kills it (#985).
PROBE_MARGIN_SECONDS = 5
ENV = 'NOTIFY_SOCKET'


def notify_socket(environ=None):
    """The address of the notification socket of the service, or None outside one."""
    return (os.environ if environ is None else environ).get(ENV) or None


def sd_notify(address, message):
    """Send ``message`` to the systemd notification socket ``address`` (``sd_notify``); an
    address that starts with ``@`` is in the abstract namespace. OSError when it fails."""
    if address.startswith('@'):
        address = '\0' + address[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_CLOEXEC) as sock:
        sock.connect(address)
        sock.sendall(message.encode('utf-8'))


class StopExtender:
    """``deadlines(started_by)`` gives the monotonic ends of the turns running now that started
    by the monotonic time ``started_by`` (``AgentRunner.deadlines``). ``address`` is the
    notification socket of the service (``notify_socket``), None without one. ``request()``
    records the time of the request to stop, the first only: it is safe in a signal handler.
    ``start()`` runs ``step`` every ``interval`` seconds, in a thread of its own, once the stop
    is requested; ``close()`` ends it."""

    def __init__(self, deadlines, address, *, log, margin=STOP_MARGIN_SECONDS,
                 interval=None, send=sd_notify, clock=time.monotonic):
        self._deadlines = deadlines
        self.address = address
        self.log = log
        self.margin = margin
        self.interval = INTERVAL_SECONDS if interval is None else interval
        self._send = send
        self._clock = clock
        self.bound = None
        self.requested = None  # the monotonic time of the request to stop
        self._told = None  # the bound the log last named
        self._silent = False  # the missing socket or a failed send, logged once
        self._closed = threading.Event()
        self._thread = None

    def request(self):
        """The stop is requested now: only the turns started by now set the bound. Only an
        assignment, for the signal handler of the loop; a later request changes nothing."""
        if self.requested is None:
            self.requested = self._clock()

    def step(self):
        """One look during a stop: the bound, raised to the farthest end of the turns running
        now that started by the request, plus the margin; while it is ahead, systemd is asked to
        wait until it. Returns the seconds asked, or None when none are (no request included)."""
        if self.requested is None:
            return None
        now = self._clock()
        ends = [end + self.margin for end in self._deadlines(self.requested)]
        if ends and (self.bound is None or max(ends) > self.bound):
            self.bound = max(ends)
        if self.bound is None or self.bound <= now:
            return None
        seconds = self.bound - now
        if self.address is None:
            if not self._silent:
                self._silent = True
                self.log('stop: no NOTIFY_SOCKET (the unit of the service without '
                         'NotifyAccess=main, or no service): the stop timeout of the service is '
                         'not extended for the turns running')
            return None
        try:
            self._send(self.address, f'EXTEND_TIMEOUT_USEC={int(seconds * 1_000_000)}')
        except OSError as exc:
            if not self._silent:
                self._silent = True
                self.log(f'stop: the extension of the stop timeout of the service failed '
                         f'({type(exc).__name__}): the stop is not extended')
            return None
        if self._told != self.bound:
            self._told = self.bound
            self.log(f'stop: the stop timeout of the service extended by {int(seconds)} seconds '
                     f'(EXTEND_TIMEOUT_USEC), until the turns running reach their limit plus '
                     f'{self.margin} seconds')
        return seconds

    def start(self):
        def run():
            while not self._closed.wait(self.interval):
                if self.requested is not None:
                    try:
                        self.step()
                    except Exception as exc:  # never the end of the loop's stop
                        self.log(f'stop: the extension of the stop timeout failed '
                                 f'({type(exc).__name__})')
        self._thread = threading.Thread(target=run, name='devloop-stop-extender', daemon=True)
        self._thread.start()

    def close(self):
        self._closed.set()
        if self._thread is not None:
            self._thread.join()
            self._thread = None


def probe(seconds, *, log=print, environ=None, interval=1, poll=0.2,
          margin=PROBE_MARGIN_SECONDS, clock=time.monotonic, sleep=time.sleep, send=sd_notify):
    """The controlled proof of the extension on the host (#978, ``ops/host/migrate.md``): run
    in a transient unit with a short ``TimeoutStopSec`` and ``NotifyAccess=main``, it waits for
    ``SIGTERM``, then simulates a turn that ends ``seconds`` later, asking for the time to its
    end plus ``margin`` seconds for the exit of the probe, as ``devloop run`` does with its own
    margin, and exits 0 when the turn ends. A stop that lasts about ``seconds`` and ends with
    ``Result=success`` proves that systemd accepts the extension; one killed at
    ``TimeoutStopSec`` that it does not."""
    stopping = threading.Event()
    previous = signal.signal(signal.SIGTERM, lambda signum, frame: stopping.set())
    try:
        log('probe: waiting for SIGTERM')
        while not stopping.is_set():
            sleep(poll)
        end = clock() + seconds
        log(f'probe: SIGTERM; a simulated turn runs {seconds} more seconds, and the stop is '
            f'asked to wait {margin} seconds more for the exit of the probe')
        extender = StopExtender(lambda started_by: [end] if clock() < end else [],
                                notify_socket(environ), log=log, margin=margin,
                                interval=interval, send=send, clock=clock)
        extender.request()
        extender.start()
        try:
            while clock() < end:
                sleep(poll)
        finally:
            extender.close()
        log('probe: the simulated turn ended: exit 0')
        return 0
    finally:
        signal.signal(signal.SIGTERM, previous)


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python3 -m devloop.stopextend',
                                     description=probe.__doc__)
    parser.add_argument('probe', choices=['probe'])
    parser.add_argument('seconds', type=int, help='how long the simulated turn runs after the '
                                                  'SIGTERM')
    args = parser.parse_args(argv)
    return probe(args.seconds, log=lambda line: print(line, flush=True))


if __name__ == '__main__':
    sys.exit(main())
