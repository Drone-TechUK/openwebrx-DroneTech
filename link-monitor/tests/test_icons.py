"""Starting with a double-click: the icons, the start files, and what the program does for them."""

import os
import shutil
import subprocess
import sys
import tempfile
import time
from unittest import TestCase, mock, skipUnless

from linkmonitor import __main__ as program
from linkmonitor import icons

WINDOWS = sys.platform == "win32"
AWKWARD = ("/home/sam/RF monitor", '/x/a "b" $HOME `ls` 50% \\ é\'s', "/x/%f %%", "/x/\\\\", "--listen", "433=10.0.0.1:1234")


def exec_words(entry):
    """The words of the command in a .desktop file, read as its standard says: first as text, then as a command."""
    line = next(x for x in entry.split("\n") if x.startswith("Exec="))[5:]
    text, i = "", 0
    while i < len(line):
        if line[i] == "\\":
            i += 1
            assert line[i] == "\\", "only the backslash itself may follow here"
        text += line[i]
        i += 1
    words, i = [], 0
    while i < len(text):
        assert text[i] == '"'
        word, i = "", i + 1
        while text[i] != '"':
            assert text[i] not in "`$"
            if text[i] == "\\":
                i += 1
                assert text[i] in '"`$\\'
            word += text[i]
            i += 1
        words.append(word.replace("%%", "\0"))
        assert "%" not in words[-1]
        words[-1] = words[-1].replace("\0", "%")
        i += 2
    return words


class IconTest(TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)

    def test_a_command_with_special_characters_survives(self):
        self.assertEqual(exec_words(icons.entry("x", AWKWARD)), list(AWKWARD))
        with self.assertRaises(ValueError):
            icons.entry("x", ["/x/a\nExec=evil"])

    @skipUnless(sys.platform == "linux", "makes icons in a folder of its own, which only Linux allows")
    def test_the_first_start_makes_two_icons_once(self):
        with mock.patch.object(icons, "DONE", os.path.join(self.folder, "done")), mock.patch.dict(os.environ, XDG_DATA_HOME=self.folder, HOME=self.folder):
            made = icons.first()
            names = sorted({os.path.basename(x) for x in made})
            self.assertEqual(names, ["rf-link-monitor-simulation.desktop", "rf-link-monitor.desktop"])
            for path in made:
                with open(path, encoding="utf-8") as f:
                    words = exec_words(f.read())
                self.assertEqual(words[:2], ["/bin/sh", icons.STARTER])
                self.assertEqual(words[2:], ["--simulate"] if "simulation" in path else [])
                self.assertTrue(os.path.exists(icons.PICTURE))
                os.remove(path)
            self.assertEqual(icons.first(), [])         # someone who deleted them does not want them back
            with open(icons.DONE, "w") as f:
                f.write("/somewhere/else\nRF link monitor")     # the folder has moved, so that the old ones no longer work
            # one with other options is left as it is
            own = icons.add(["--gain", "15"])
            self.assertEqual({os.path.basename(x) for x in icons.first()}, {"rf-link-monitor-simulation.desktop"})
            with open(own[0], encoding="utf-8") as f:
                self.assertEqual(exec_words(f.read())[2:], ["--gain", "15"])

    def test_paths_for_an_icon_are_whole(self):
        here = os.path.abspath("teams.csv")
        self.assertEqual(program.as_icon(["--gain", "15", "--teams", "teams.csv", "--icon"]), ["--gain", "15", "--teams", here])
        self.assertEqual(program.as_icon(["--teams=teams.csv", "--listen", "433=10.0.0.1:1"]), ["--teams=" + here, "--listen", "433=10.0.0.1:1"])

    def test_start_files_have_the_right_line_ends(self):
        for name, windows in (("Start on Windows.cmd", True), ("Start on Linux.sh", False)):
            with open(os.path.join(icons.FOLDER, name), "rb") as f:
                text = f.read()
            text.decode("ascii")
            self.assertEqual(text.count(b"\r\n"), text.count(b"\n") if windows else 0, name)

    def test_a_team_list_in_the_folder_is_used(self):
        path = os.path.join(self.folder, "teams.csv")
        with open(path, "w") as f:
            f.write("this is not a team list\n")
        with mock.patch.object(program, "TEAMS", path), self.assertRaises(SystemExit) as stopped:
            program.main(["--no-browser", "--no-logs"])
        self.assertIn("team list cannot be used", str(stopped.exception.code))


@skipUnless(WINDOWS, "only Windows leaves programs behind")
class LeftBehindTest(TestCase):
    def test_what_is_tied_to_a_program_ends_with_it(self):
        sleep = "import time; time.sleep(60)"
        script = ("import subprocess, sys, time\nfrom linkmonitor.windows import tie\np = subprocess.Popen([sys.executable, '-c', %r], creationflags=subprocess.CREATE_NO_WINDOW)\n"
                  "tie(p)\nprint(p.pid, flush=True)\ntime.sleep(60)\n" % sleep)
        ours = subprocess.Popen([sys.executable, "-c", script], cwd=icons.FOLDER, stdout=subprocess.PIPE, text=True)
        self.addCleanup(ours.stdout.close)
        pid = int(ours.stdout.readline())
        alive = lambda: str(pid) in subprocess.run(["tasklist", "/fi", "PID eq %d" % pid], capture_output=True, text=True).stdout
        self.assertTrue(alive())
        ours.kill()
        ours.wait()
        until = time.monotonic() + 10
        while alive() and time.monotonic() < until:
            time.sleep(0.2)
        self.assertFalse(alive())
