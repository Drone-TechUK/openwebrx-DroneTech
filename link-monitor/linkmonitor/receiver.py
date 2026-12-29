"""Reads an RTL-SDR through rtl_tcp, which is the same program on Windows, Linux and Android.

Its other tool, rtl_sdr, must not be used through a pipe on Windows: it corrupts the samples there.
"""

import os
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time

import numpy as np


class ReceiverError(Exception):
    """Says, in words for the person using it, why there are no samples."""


class RtlTcp:
    """A connection to rtl_tcp. The protocol has no way to transmit."""

    FREQUENCY, RATE, FIXED_GAIN, GAIN, PPM = 1, 2, 3, 4, 5
    PATIENCE = 3.0      # seconds without a sample before the receiver is taken for lost

    def __init__(self, host, port):
        try:
            self.socket = socket.create_connection((host, port), self.PATIENCE)
            hello = self._exactly(12)
        except OSError as e:
            raise ReceiverError("Cannot reach rtl_tcp at %s, port %d" % (host, port)) from e
        if hello[:4] != b"RTL0":
            self.close()
            raise ReceiverError("What answers at %s, port %d, is not rtl_tcp" % (host, port))

    def tune(self, centre, rate, gain, ppm=0):
        """`gain` is in dB, or None to leave it to the receiver."""
        self._send(self.RATE, rate)
        if ppm:
            self._send(self.PPM, ppm)
        self._send(self.FREQUENCY, centre)
        self._send(self.FIXED_GAIN, 0 if gain is None else 1)
        if gain is not None:
            self._send(self.GAIN, round(gain * 10))

    def _send(self, command, value):
        try:
            self.socket.sendall(struct.pack(">BI", command, value & 0xFFFFFFFF))
        except OSError as e:
            raise ReceiverError("The receiver was lost") from e

    def _exactly(self, count):
        data, have = bytearray(count), 0
        view = memoryview(data)
        while have < count:
            got = self.socket.recv_into(view[have:])
            if not got:
                raise ConnectionError
            have += got
        return data

    def read(self, count):
        """The next `count` bytes: I and Q in turn, 8 bits each."""
        try:
            return np.frombuffer(self._exactly(count), np.uint8)
        except OSError as e:
            raise ReceiverError("The receiver was lost") from e

    def close(self):
        try:
            self.socket.close()
        except (AttributeError, OSError):
            pass


# what rtl_tcp says, and what that means
TROUBLES = (
    ("No supported devices found", "No RTL-SDR found. Plug it in"),
    ("claimed by second instance", "Another program, or Linux's own TV driver, is using the RTL-SDR. Close it, or plug the receiver in again"),
    ("usb_claim_interface error", "Another program is using the RTL-SDR"),
    ("rtl-sdr.rules", "This computer does not let you open the RTL-SDR. Install the rtl-sdr package, then plug the receiver in again"),
    ("usb_open error -12", "Windows has the wrong driver for the RTL-SDR. Run Zadig and choose WinUSB for it"),
    ("usb_open error", "The RTL-SDR could not be opened. Unplug it and plug it in again"),
    ("bind error", "rtl_tcp could not start, because its port is taken"),
)


def find_program(given=None):
    """Where rtl_tcp is, or None. It may lie beside this program, which is the easiest place on Windows."""
    name = "rtl_tcp.exe" if sys.platform == "win32" else "rtl_tcp"
    if given:
        given = os.path.join(given, name) if os.path.isdir(given) else given
        return shutil.which(given)
    beside = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return shutil.which(name) or shutil.which(name, path=os.pathsep.join((os.getcwd(), beside)))


class Program:
    """rtl_tcp, started and stopped by us, for one of the receivers plugged into this computer."""

    START = 6.0         # seconds it may take to start listening

    def __init__(self, path, device=0):
        self.path, self.device = path, device
        self.process, self.said = None, []

    def connect(self):
        """Start it if need be, and return an `RtlTcp`."""
        self.stop()
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.said = []
        try:
            self.process = subprocess.Popen(
                [self.path, "-a", "127.0.0.1", "-p", str(port), "-d", str(self.device)],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if sys.platform == "win32":
                from linkmonitor.windows import tie
                tie(self.process)
        except OSError as e:
            raise ReceiverError("rtl_tcp could not be started: %s" % e) from e
        threading.Thread(target=self._listen, args=(self.process, self.said), daemon=True).start()
        until = time.monotonic() + self.START
        while time.monotonic() < until:
            if self.process.poll() is not None:
                time.sleep(0.1)         # for its last words
                raise ReceiverError(self.trouble())
            try:
                return RtlTcp("127.0.0.1", port)
            except ReceiverError:
                time.sleep(0.1)
        raise ReceiverError(self.trouble())

    @staticmethod
    def _listen(process, said):
        with process.stdout:
            for line in process.stdout:
                said.append(line.decode("utf-8", "replace").strip())
                del said[:-30]

    def trouble(self):
        text = "\n".join(self.said)
        for sign, meaning in TROUBLES:
            if sign in text:
                return meaning
        last = next((x for x in reversed(self.said) if x), "")
        return "rtl_tcp stopped" + (", saying: " + last if last else "")

    def stop(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(3)
            except subprocess.TimeoutExpired:
                self.process.kill()
        self.process = None


class Remote:
    """An rtl_tcp that is running already, here or on another computer."""

    def __init__(self, host, port):
        self.host, self.port = host, port

    def connect(self):
        return RtlTcp(self.host, self.port)

    def stop(self):
        pass
