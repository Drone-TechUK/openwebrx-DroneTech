"""A stand-in for a receiver: it speaks as rtl_tcp does, and sends simulated signals at the pace of real ones.

    python3 -m linkmonitor.simulated [PORT]

So everything after the receiver itself can be tried without one.
"""

import socket
import struct
import sys
import threading
import time

from linkmonitor.live import leave_stopping_to_main
from linkmonitor.scenarios import SCENARIOS, SECONDS
from linkmonitor.simulator import Scene

SESSION, QUIET = "busy", 5      # the session to repeat, and the seconds of silence between
BLOCK = 60000                   # samples sent at once


def signals(centre, rate, session=SESSION):
    """Raw samples without end, for whatever the receiver is tuned to."""
    band = "433" if centre < 800e6 else "868"
    make = next(s for s in SCENARIOS if s["id"] == session)[band]
    turn = 1
    while True:
        yield from Scene(centre, make(), SECONDS, rate, seed=turn).blocks(BLOCK)
        yield from Scene(centre, [], QUIET, rate, seed=turn).blocks(BLOCK)
        turn += 1


def serve(listener, session=SESSION, pace=1.0):
    """Answer one client after another, as rtl_tcp does."""
    while True:
        try:
            client, _ = listener.accept()
        except OSError:
            return
        with client:
            try:
                _attend(client, session, pace)
            except OSError:
                pass            # it has gone


def _attend(client, session, pace):
    tuned = {"centre": 433920000, "rate": 2400000, "turn": 0}
    client.sendall(b"RTL0" + struct.pack(">II", 5, 29))         # an R820T tuner with 29 gains

    def obey():
        with client.makefile("rb") as orders:
            while True:
                order = orders.read(5)
                if len(order) < 5:
                    return
                command, value = struct.unpack(">BI", order)
                if command in (1, 2):
                    tuned["centre" if command == 1 else "rate"] = value
                    tuned["turn"] += 1

    threading.Thread(target=_quietly, args=(obey,), daemon=True).start()
    time.sleep(0.05)
    due = time.monotonic()
    while True:
        turn, rate = tuned["turn"], tuned["rate"]
        for raw in signals(tuned["centre"], rate, session):
            if tuned["turn"] != turn:
                break
            client.sendall(raw.tobytes())
            due += len(raw) / 2 / rate / pace
            wait = due - time.monotonic()
            if wait > 0:
                time.sleep(wait)


def _quietly(work):
    try:
        work()
    except OSError:
        pass


def listen(port=0):
    listener = socket.socket()
    if sys.platform != "win32":         # there it would let two programs share the port
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", port))
    listener.listen(1)
    return listener


def run(pipe, session=SESSION):
    """In a process of its own: say which port it took, then serve until the other end of the pipe is gone."""
    leave_stopping_to_main()
    listener = listen()
    pipe.send(listener.getsockname()[1])
    threading.Thread(target=serve, args=(listener, session), daemon=True).start()
    try:
        pipe.recv()
    except EOFError:
        pass


if __name__ == "__main__":
    with listen(int(sys.argv[1]) if len(sys.argv) > 1 else 1234) as listener:
        print("A simulated receiver is listening on port %d. Press Ctrl+C to stop it." % listener.getsockname()[1])
        try:
            serve(listener)
        except KeyboardInterrupt:
            pass
