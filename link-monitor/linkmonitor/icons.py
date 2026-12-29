"""Puts icons on the desktop and among the apps, so that the monitor starts with a double-click."""

import os
import re
import subprocess
import sys

NAME = "RF link monitor"
# the folder with the files that people start: this package lies in it, unless it was installed elsewhere
FOLDER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STARTER = os.path.join(FOLDER, "Start on Windows.cmd" if sys.platform == "win32" else "Start on Linux.sh")
PICTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icon.ico" if sys.platform == "win32" else "icon.png")
# This folder, and the icons that were made for it, line by line. Someone who deletes one does not want it back
DONE = os.path.join(FOLDER, ".icons")

# Everything comes in through the environment, so that no path can be taken for a command
WINDOWS = """
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$shell = New-Object -ComObject WScript.Shell
foreach ($place in 'Desktop', 'Programs') {
    $folder = [Environment]::GetFolderPath($place)
    if (-not $folder) { continue }
    $link = $shell.CreateShortcut((Join-Path $folder ($env:LM_NAME + '.lnk')))
    $link.TargetPath = $env:LM_STARTER
    $link.Arguments = $env:LM_OPTIONS
    $link.WorkingDirectory = $env:LM_FOLDER
    $link.IconLocation = $env:LM_PICTURE + ',0'
    $link.Description = 'Lists the radio links on the air. It only receives.'
    $link.Save()
    $link.FullName
}
"""


class IconError(Exception):
    pass


def _name(options):
    return NAME + (" simulation" if "--simulate" in options else "")


def _done():
    """The icons that were made since this folder is where it is now."""
    try:
        with open(DONE, encoding="utf-8") as f:
            folder, *names = f.read().split("\n")
        return names if folder == FOLDER else []
    except (OSError, ValueError):
        return []


def first():
    """The first time that the monitor is started from this folder: one icon for real use, and one to try it."""
    return [path for options in ([], ["--simulate"]) if _name(options) not in _done() for path in add(options)]


def add(options):
    """An icon that starts the monitor with these options. Gives the files that were made."""
    if not os.path.exists(STARTER):
        raise IconError("%s is missing, which an icon would start" % STARTER)
    name = _name(options)
    try:
        made = _windows(name, options) if sys.platform == "win32" else _linux(name, options)
        names = [x for x in _done() if x != name]
        with open(DONE, "w", encoding="utf-8") as f:
            f.write("\n".join([FOLDER, *names, name]))
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        raise IconError(str(e))
    return made


def _windows(name, options):
    told = dict(os.environ, LM_NAME=name, LM_STARTER=STARTER, LM_OPTIONS=subprocess.list2cmdline(options), LM_FOLDER=FOLDER, LM_PICTURE=PICTURE)
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", WINDOWS], env=told,
                       stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace", timeout=60)
    if r.returncode:
        raise OSError((r.stderr.strip().splitlines() or ["PowerShell failed"])[0])
    return r.stdout.split("\n")[:-1]


def _linux(name, options):
    file = name.lower().replace(" ", "-") + ".desktop"
    home = os.path.expanduser("~")
    apps = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share"), "applications")
    os.makedirs(apps, exist_ok=True)
    made = [os.path.join(apps, file)]
    try:
        desktop = subprocess.run(["xdg-user-dir", "DESKTOP"], capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        desktop = ""
    # without a desktop folder it names the home folder
    if desktop and os.path.isdir(desktop) and not os.path.samefile(desktop, home):
        made.append(os.path.join(desktop, file))
    for path in made:
        with open(path, "w", encoding="utf-8") as f:
            # GNOME looks for the first word as it stands here, and would not find a folder with a % in its name
            f.write(entry(name, ["/bin/sh", STARTER, *options]))
        os.chmod(path, 0o755)
    for path in made[1:]:
        # Ubuntu starts an icon on the desktop only once it is marked as trusted
        try:
            subprocess.run(["gio", "set", path, "metadata::trusted", "true"], capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            pass                # right-click, Allow Launching does the same
    return made


def entry(name, command):
    """What a .desktop file says. It has rules of its own for special characters in commands, and for all of its text."""
    if any(c in x for x in command for c in "\r\n"):
        raise ValueError("The name of this folder has a line break in it")
    text = lambda x: x.replace("\\", "\\\\")
    word = lambda x: '"%s"' % re.sub(r'(["`$\\])', r"\\\1", x).replace("%", "%%")
    return "\n".join(["[Desktop Entry]", "Type=Application", "Name=" + name, "Comment=Lists the radio links on the air. It only receives.",
                      "Exec=" + text(" ".join(map(word, command))), "Icon=" + text(PICTURE), "Terminal=true", "Categories=Utility;HamRadio;", ""])
