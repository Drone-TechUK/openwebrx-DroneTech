"""Starts the link monitor: listens to the receivers, and opens the page that shows what they hear."""

import argparse
import multiprocessing
import os
import re
import signal
import socket
import sys
import threading
import webbrowser

from linkmonitor import simulated
from linkmonitor.live import CENTRES, Station, Store
from linkmonitor.logs import LogBook, Reviews
from linkmonitor.receiver import Program, Remote, find_program
from linkmonitor.server import Server
from linkmonitor.teams import ListError, load

# where logs are kept. Simulated ones go into a folder of their own inside it
LOGS = os.path.join(os.path.expanduser("~"), "RF link monitor logs")

EXAMPLE = os.path.join(os.path.dirname(__file__), "example-teams.csv")

GET_IT = {
    "win32": "rtl_tcp was not found. Download the Windows release from https://github.com/rtlsdrblog/rtl-sdr-blog/releases, "
             "unpack it, and give its folder: --rtl-tcp C:\\path\\to\\folder",
    "linux": "rtl_tcp was not found. Install it with: sudo apt install rtl-sdr",
    "darwin": "rtl_tcp was not found. Install it with: brew install librtlsdr",
}


def listen_to(text):
    """`433`, `868`, or one of them with the address of an rtl_tcp that is running already: `868=192.168.1.20:1234`."""
    match = re.fullmatch(r"(\w+)(?:=([^:]+):(\d+))?", text)
    if not match or match[1] not in CENTRES:
        raise argparse.ArgumentTypeError("%r is not a band. Use %s, or %s=ADDRESS:PORT" % (text, " or ".join(CENTRES), next(iter(CENTRES))))
    return match[1], match[2] and Remote(match[2], int(match[3]))


def options(argv=None):
    p = argparse.ArgumentParser(prog="linkmonitor", description="Lists the RC and telemetry links on the air. It only receives.")
    p.add_argument("--simulate", action="store_true", help="use simulated receivers, one for each band")
    p.add_argument("--listen", action="append", type=listen_to, metavar="BAND", default=None,
                   help="the band to listen to, 433 or 868. Give it again for a second receiver. "
                        "BAND=ADDRESS:PORT uses an rtl_tcp that is running already. Usually 433")
    p.add_argument("--teams", metavar="FILE", help="the list of teams and their radios' IDs, as CSV")
    p.add_argument("--gain", type=float, default=28.0, metavar="DB", help="receiver gain in dB. Lower it if the page says overloaded. Usually 28")
    p.add_argument("--auto-gain", action="store_true", help="let the receiver set its gain. Signal strengths then mean less")
    p.add_argument("--ppm", type=int, default=0, help="how far off the receiver's crystal is, in parts per million")
    p.add_argument("--rtl-tcp", metavar="PATH", help="where the rtl_tcp program is, if it is not found by itself")
    p.add_argument("--port", type=int, default=8433, help="the port of the page. Usually 8433")
    p.add_argument("--share", action="store_true", help="let other devices on this network see the page. Anyone on the network can then see it")
    p.add_argument("--keep", type=float, default=30, metavar="MINUTES", help="how far back the live page goes. Usually 30 minutes")
    p.add_argument("--logs", metavar="FOLDER", default=LOGS, help="where to keep the logs. Usually %(default)s")
    p.add_argument("--new-log", type=float, metavar="MINUTES", help="begin a new log this often, or never if 0. Usually what was last set on the page, "
                                                                    "which is 60 to begin with")
    p.add_argument("--no-logs", action="store_true", help="save nothing")
    p.add_argument("--no-browser", action="store_true", help="do not open the page")
    o = p.parse_args(argv)
    if o.keep < 5:
        p.error("--keep must be at least 5 minutes")
    if o.new_log is not None and not (o.new_log == 0 or 1 <= o.new_log <= 1440):
        p.error("--new-log must be 0, or 1 to 1440 minutes")
    return o


def address():
    """This computer's address on its network, as well as can be told. Nothing is sent."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0]
        except OSError:
            return socket.gethostname()


def main(argv=None):
    o = options(argv)
    try:
        teams = load(o.teams or EXAMPLE) if o.teams or o.simulate else []
    except (OSError, ListError) as e:
        sys.exit("The team list cannot be used.\n%s" % e)

    helpers = []
    if o.simulate:
        listening = []
        context = multiprocessing.get_context("spawn")
        for band in [b for b, _ in o.listen] if o.listen else CENTRES:
            pipe, other = context.Pipe()
            process = context.Process(target=simulated.run, args=(other,), daemon=True)
            process.start()
            other.close()
            helpers.append((pipe, process))
            listening.append((band, Remote("127.0.0.1", pipe.recv())))
    else:
        listening, device, program = o.listen or [("433", None)], 0, None
        for i, (band, source) in enumerate(listening):
            if source is None:
                program = program or find_program(o.rtl_tcp)
                if program is None:
                    sys.exit(GET_IT.get(sys.platform, GET_IT["linux"]) + "\nTo try the monitor without a receiver: linkmonitor --simulate")
                listening[i] = band, Program(program, device)
                device += 1
    if len({band for band, _ in listening}) < len(listening):
        sys.exit("Two receivers cannot listen to one band.")

    store = Store(o.keep * 60, o.simulate)
    stations = []

    def move(number, band):
        if band not in CENTRES or not 0 <= number < len(stations) or any(s.band == band for s in stations):
            return False
        stations[number].move(band)
        store.receivers = [s.band for s in stations]
        return True

    folder = os.path.join(o.logs, "simulated") if o.simulate else o.logs
    book = reviews = None
    if not o.no_logs:
        try:
            book, reviews = LogBook(store, folder, o.new_log), Reviews(folder)
        except OSError as e:
            sys.exit("The logs cannot be kept in %s.\n%s\nChoose another folder with --logs FOLDER, or save nothing with --no-logs." % (folder, e))
    try:
        server = Server(("0.0.0.0" if o.share else "127.0.0.1", o.port), store, move, book, reviews)
    except OSError:
        sys.exit("Port %d is taken. Is the monitor running already? If not, choose another: --port %d" % (o.port, o.port + 1))
    done = threading.Event()
    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):      # the last is Ctrl+Break, on Windows
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_: done.set())
    try:
        carry = book.carry() if book else {}
        if book:
            book.start()
        for band, source in listening:
            stations.append(Station(store, source, band, teams, None if o.auto_gain else o.gain, o.ppm, carry))
        store.receivers = [s.band for s in stations]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        welcome(o, book)
        while not done.wait(0.5):       # in steps, since Windows does not interrupt a longer wait
            pass
        server.shutdown()
    finally:
        for station in stations:
            station.stop()
        if book:
            book.stop()
            reviews.close()
        for pipe, process in helpers:
            pipe.close()
            process.join(3)


def welcome(o, book):
    page = "http://localhost:%d/" % o.port
    print("RF link monitor%s: %s" % (" (simulated signals)" if o.simulate else "", page))
    if o.share:
        print("From other devices on this network: http://%s:%d/" % (address(), o.port))
    if not o.simulate and not o.teams:
        print("No team list was given, so no link will show a team's name. Add one with --teams FILE.")
    print("Logs are kept in %s" % book.folder if book else "Nothing is being saved.")
    print("Press Ctrl+C to stop.", flush=True)
    if not o.no_browser:
        webbrowser.open(page)


if __name__ == "__main__":
    main()
