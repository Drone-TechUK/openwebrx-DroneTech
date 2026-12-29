"""Starts the link monitor: listens to the receivers, and opens the page that shows what they hear."""

import argparse
import json
import multiprocessing
import os
import re
import signal
import socket
import sys
import threading
import urllib.request
import webbrowser

from linkmonitor import icons, simulated
from linkmonitor.live import CENTRES, Station, Store
from linkmonitor.logs import LogBook, Reviews
from linkmonitor.receiver import Program, Remote, find_program
from linkmonitor.server import Server
from linkmonitor.teams import ListError, load

# where logs are kept. Simulated ones go into a folder of their own inside it
LOGS = os.path.join(os.path.expanduser("~"), "RF link monitor logs")

EXAMPLE = os.path.join(os.path.dirname(__file__), "example-teams.csv")
# used if it is there and no other list was given
TEAMS = os.path.join(icons.FOLDER, "teams.csv")

GET_IT = {
    "win32": "rtl_tcp was not found. Download Release.zip from https://github.com/rtlsdrblog/rtl-sdr-blog/releases, "
             "and copy rtl_tcp.exe and rtlsdr.dll from its x64 folder into\n" + icons.FOLDER,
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
    p = argparse.ArgumentParser(prog="linkmonitor", description="Lists the RC and telemetry links on the air. It only receives.", allow_abbrev=False)
    p.add_argument("--simulate", action="store_true", help="use simulated receivers, one for each band")
    p.add_argument("--listen", action="append", type=listen_to, metavar="BAND", default=None,
                   help="the band to listen to, 433 or 868. Give it again for a second receiver. "
                        "BAND=ADDRESS:PORT uses an rtl_tcp that is running already. Usually 433")
    p.add_argument("--teams", metavar="FILE", help="the list of teams and their radios' IDs, as CSV. Usually teams.csv beside the README, if it is there")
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
    p.add_argument("--icon", action="store_true", help="put an icon on the desktop that starts the monitor with the other options given here, and stop")
    # given by the files that people start with a double-click
    p.add_argument("--starter", action="store_true", help=argparse.SUPPRESS)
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


def as_icon(argv):
    """The options for an icon. It starts from another folder, so that paths must be whole."""
    out = []
    for word in argv:
        name, given, value = word.partition("=")
        if out and out[-1] in ("--teams", "--logs", "--rtl-tcp"):
            word = os.path.abspath(word)
        elif given and name in ("--teams", "--logs", "--rtl-tcp"):
            word = name + "=" + os.path.abspath(value)
        if word not in ("--icon", "--starter"):
            out.append(word)
    return out


def make_icons(make, *args):
    try:
        made = make(*args)
    except icons.IconError as e:
        return "No icon could be made. %s" % e
    return made and "Next time, start it from its icon on the desktop or among your apps."


def running(port):
    """What the monitor on this port says of itself, or None if there is none."""
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open("http://127.0.0.1:%d/live.json" % port, timeout=5) as r:
            found = json.loads(r.read())
        return found if "run" in found else None
    except (OSError, ValueError, TypeError):
        return None


def main(argv=None):
    o = options(argv)
    if o.icon:
        print(make_icons(icons.add, as_icon(sys.argv[1:] if argv is None else argv)))
        return
    if o.starter:
        # before anything that can fail: without a receiver, the other icon is the way on
        note = make_icons(icons.first)
        if note:
            print(note, flush=True)
    if not o.teams and not o.simulate and os.path.exists(TEAMS):
        o.teams = TEAMS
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
                    without = "start the icon named %s simulation" % icons.NAME if o.starter else "linkmonitor --simulate"
                    sys.exit(GET_IT.get(sys.platform, GET_IT["linux"]) + "\n\nTo try the monitor without a receiver: " + without)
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
        other = running(o.port)
        if other is None:
            sys.exit("Port %d is taken by another program. Choose another: --port %d" % (o.port, o.port + 1))
        if other["simulated"] != o.simulate:
            sys.exit("The monitor is running already, with %s signals. Stop that one first." % ("simulated" if other["simulated"] else "real"))
        print("The monitor is running already. This is its page: http://localhost:%d/" % o.port)
        if not o.no_browser:
            webbrowser.open("http://localhost:%d/" % o.port)
        return
    done, saved = threading.Event(), threading.Event()
    # SIGBREAK is Ctrl+Break on Windows, and SIGHUP comes when the terminal's window is closed
    for name in ("SIGINT", "SIGTERM", "SIGBREAK", "SIGHUP"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_: done.set())
    if sys.platform == "win32":
        from linkmonitor.windows import before_closing
        before_closing(done, saved)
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
        if done.is_set() and book:
            book.save_now()             # first of all, in case there is no time for the rest
        for station in stations:
            station.stop()
        if book:
            book.stop()
            reviews.close()
        saved.set()
        for pipe, process in helpers:
            pipe.close()
            process.join(3)


def welcome(o, book):
    page = "http://localhost:%d/" % o.port
    print("RF link monitor%s: %s" % (" (simulated signals)" if o.simulate else "", page))
    if o.share:
        print("From other devices on this network: http://%s:%d/" % (address(), o.port))
    if not o.simulate:
        print("Team names come from %s" % o.teams if o.teams else "There is no team list, so no link will show a team's name. Save yours as\n%s" % TEAMS)
    print("Logs are kept in %s" % book.folder if book else "Nothing is being saved.")
    print("To stop, close this window." if o.starter else "Press Ctrl+C to stop.", flush=True)
    if not o.no_browser:
        webbrowser.open(page)


if __name__ == "__main__":
    main()
