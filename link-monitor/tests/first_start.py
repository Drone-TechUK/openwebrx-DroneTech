"""The first start on a computer that has nothing yet, as a person does it: open the start file, say yes, use the icon, close
the window. It installs uv and leaves icons behind, so it is for a computer that is thrown away afterwards:

    python3 tests/first_start.py
"""

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request

WINDOWS = sys.platform == "win32"
FOLDER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STARTER = os.path.join(FOLDER, "Start on Windows.cmd" if WINDOWS else "Start on Linux.sh")
PYTHON = os.path.join(FOLDER, ".venv", *(("Scripts", "python.exe") if WINDOWS else ("bin", "python")))
LOGS = os.path.join(os.path.expanduser("~"), "RF link monitor logs", "simulated")


def page():
    """The links that the monitor lists, or None if it is not running."""
    try:
        with urllib.request.urlopen("http://127.0.0.1:8433/live.json", timeout=5) as r:
            return [x["name"] for b in json.loads(r.read())["changes"] for x in b["links"]]
    except OSError:
        return None


def trouble():
    """What the page says is wrong with the receiver."""
    try:
        with urllib.request.urlopen("http://127.0.0.1:8433/live.json", timeout=5) as r:
            return json.loads(r.read())["changes"][0]["status"]["problem"]
    except (OSError, IndexError, KeyError):
        return None


def wait(what, ready, seconds):
    began = time.monotonic()
    while time.monotonic() - began < seconds:
        found = ready()
        if found:
            print("ok   %s, after %.1f s: %s" % (what, time.monotonic() - began, found), flush=True)
            return found
        time.sleep(0.2)
    raise SystemExit("FAIL %s, not after %d s" % (what, seconds))


def programs():
    """What is still running of the monitor."""
    if WINDOWS:
        ask = "Get-CimInstance Win32_Process | Where-Object { $_.Name -match '^(python|uv|rtl_tcp)' } | ForEach-Object { $_.CommandLine }"
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ask], capture_output=True, text=True).stdout
        return [x for x in out.splitlines() if "linkmonitor" in x or "spawn_main" in x]
    return subprocess.run(["pgrep", "-af", "python -m linkmonitor|spawn_main|rtl_tcp -a"], capture_output=True, text=True).stdout.splitlines()


def last_log():
    ask = "import json; from linkmonitor.logs import listing; print(json.dumps(listing(%r)[-1]))" % LOGS
    x = json.loads(subprocess.run([PYTHON, "-c", ask], cwd=FOLDER, capture_output=True, text=True, check=True).stdout)
    return {"seconds": round(x["to"] - x["from"], 1), "until": x["to"], "closed": x["closed"], "links": x["links"]}


def console():
    """The monitor's own window. The browser may show the same title."""
    import ctypes
    user, found = ctypes.windll.user32, []

    @ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
    def look(window, _):
        title, kind = ctypes.create_unicode_buffer(200), ctypes.create_unicode_buffer(200)
        user.GetWindowTextW(ctypes.c_void_p(window), title, 200)
        user.GetClassNameW(ctypes.c_void_p(window), kind, 200)
        if "RF link monitor" in title.value and kind.value in ("ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS"):
            found.append((window, kind.value, title.value))
        return 1

    user.EnumWindows(look, 0)
    return found and found[0]


def close_window(window):
    import ctypes
    ctypes.windll.user32.PostMessageW(ctypes.c_void_p(window[0]), 0x0010, 0, 0)         # what the cross in its corner sends


def ended(what, by):
    wait(what + ": the page is gone", lambda: page() is None, 15)
    wait(what + ": nothing is left running", lambda: not programs(), 15)
    log = last_log()
    lost = by - log["until"]
    print("%s %s: the log has all but the last %.1f s. %s" % ("ok  " if lost < 12 else "FAIL", what, lost, log), flush=True)
    if lost >= 12:
        raise SystemExit(1)


def windows():
    with open("first.txt", "w") as said:
        # there is no receiver and no rtl_tcp, as on any new computer
        first = subprocess.Popen([STARTER], stdin=subprocess.PIPE, stdout=said, stderr=said)
        first.stdin.write(b"y\r\n")
        first.stdin.close()
        try:
            first.wait(300)
        finally:
            with open("first.txt", errors="replace") as f:
                text = f.read()
            print(text[-2500:], flush=True)
        wait("it says what is missing, and what to do", lambda: "rtl_tcp was not found" in text and "simulation" in text, 1)
        places = subprocess.run(["powershell", "-NoProfile", "-Command", "[Environment]::GetFolderPath('Desktop'); [Environment]::GetFolderPath('Programs')"],
                                capture_output=True, text=True).stdout.split("\n")[:2]
        found = [os.path.join(p, n) for p in places for n in ("RF link monitor.lnk", "RF link monitor simulation.lnk")]
        wait("four icons", lambda: all(map(os.path.exists, found)) and found, 30)
    for turn in (1, 2):
        os.startfile(found[1])                  # a double-click on the desktop
        wait("start %d from the icon lists links" % turn, page, 60)
        window = wait("its window", console, 5)
        time.sleep(4)
        close_window(window)
        ended("closed window %d" % turn, time.time())


def linux():
    import pty

    def start(*command):
        pid, terminal = pty.fork()
        if not pid:
            os.chdir("/")
            os.execvp(command[0], command)
        os.set_blocking(terminal, False)
        return pid, terminal

    def read(terminal):
        try:
            return os.read(terminal, 100000)
        except OSError:
            return b""

    _, terminal = start(STARTER, "--no-browser")
    said = [b""]

    def listens():
        said[0] += read(terminal)
        if b"[Y/n]" in said[0]:         # for uv, and then for the receiver's software
            print(said[0].decode(errors="replace"))
            said[0] = b""
            os.write(terminal, b"y\n")
        return trouble()
    try:
        found = wait("first start, without a receiver, says so on the page", listens, 300)
        if "No RTL-SDR found" not in found:
            raise SystemExit("FAIL that is not the trouble")
    finally:
        said[0] += read(terminal)
        print(said[0].decode(errors="replace")[-1200:], flush=True)
    apps = os.path.expanduser("~/.local/share/applications/rf-link-monitor-simulation.desktop")
    wait("an icon", lambda: os.path.exists(apps) and apps, 30)
    os.close(terminal)
    wait("closed window: nothing is left running", lambda: page() is None and not programs(), 15)
    _, terminal = start("/bin/sh", STARTER, "--simulate", "--no-browser")       # what the other icon does
    wait("the simulation lists links", page, 60)
    time.sleep(3)
    os.close(terminal)
    ended("closed window", time.time())


if __name__ == "__main__":
    if shutil.which("uv"):
        away = os.path.dirname(shutil.which("uv"))
        print("uv is here already, in %s, which is left out" % away)
        os.environ["PATH"] = os.pathsep.join(p for p in os.environ["PATH"].split(os.pathsep) if os.path.normcase(p.rstrip("\\/")) != os.path.normcase(away))
    (windows if WINDOWS else linux)()
    print("all passed")
