"""The whole program, started and stopped as a person would, on whatever system this is."""

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from unittest import TestCase

from linkmonitor.logs import listing

WINDOWS = sys.platform == "win32"


class ProgramTest(TestCase):
    def start(self, *options):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        folder = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.logs = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.logs, True)
        program = subprocess.Popen(
            [sys.executable, "-m", "linkmonitor", "--no-browser", "--port", str(self.port), "--logs", self.logs, *options], cwd=folder,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if WINDOWS else 0)
        self.addCleanup(program.stdout.close)
        self.addCleanup(lambda: program.poll() is None and program.kill())
        return program

    def ask(self):
        with urllib.request.urlopen("http://127.0.0.1:%d/live.json" % self.port, timeout=10) as r:
            return {b["band"]: b for b in json.loads(r.read())["changes"]}

    def wait_for(self, program, ready, seconds=60):
        until, bands = time.monotonic() + seconds, None
        while time.monotonic() < until:
            self.assertIsNone(program.poll(), "it stopped by itself")
            try:
                bands = self.ask()
                if ready(bands):
                    return bands
            except OSError:
                pass            # it is still starting
            time.sleep(0.5)
        self.fail("This is all there was after %d seconds: %s" % (seconds, {k: (b["status"], b["links"]) for k, b in (bands or {}).items()}))

    def stop(self, program, how="SIGINT"):
        program.send_signal(signal.CTRL_BREAK_EVENT if WINDOWS else getattr(signal, how))
        said, _ = program.communicate(timeout=30)
        self.assertEqual(program.returncode, 0, said)
        self.assertNotIn("Traceback", said)
        return said

    def test_it_lists_simulated_radios_and_stops_when_told(self):
        program = self.start("--simulate")
        bands = self.wait_for(program, lambda b: len(b.get("433", {}).get("links", ())) >= 2 and b.get("868", {}).get("links"))
        self.assertIn("Team 9 Harrier", [x["team"] for x in bands["433"]["links"]])
        self.assertIsNone(bands["433"]["status"]["problem"])
        self.assertIn("simulated signals", self.stop(program))
        with self.assertRaises(OSError):
            self.ask()
        # what it heard is on disk, whole and closed
        log, = listing(os.path.join(self.logs, "simulated"))
        self.assertTrue(log["closed"])
        self.assertGreaterEqual(log["links"], 3)

    def test_a_second_start_leads_to_the_first(self):
        program = self.start("--simulate")
        self.wait_for(program, lambda b: b)
        port = self.port
        again = self.start("--simulate", "--port", str(port))
        said, _ = again.communicate(timeout=60)
        self.assertEqual(again.returncode, 0, said)
        self.assertIn("running already", said)
        real = self.start("--listen", "433=127.0.0.1:1", "--port", str(port))
        said, _ = real.communicate(timeout=60)
        self.assertEqual(real.returncode, 1, said)
        self.assertIn("with simulated signals. Stop that one first", said)
        self.port = port
        # closing the terminal's window stops it as well
        self.stop(program, "SIGHUP")

    def test_it_waits_for_a_receiver_that_is_not_there(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            nobody = s.getsockname()[1]
        program = self.start("--listen", "433=127.0.0.1:%d" % nobody)
        bands = self.wait_for(program, lambda b: b.get("433", {}).get("status"))
        self.assertIn("Cannot reach rtl_tcp", bands["433"]["status"]["problem"])
        self.stop(program)
