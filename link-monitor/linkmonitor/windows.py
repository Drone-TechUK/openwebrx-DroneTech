"""What only Windows needs: how it ends programs when their window is closed."""

import ctypes
from ctypes import c_int64, c_size_t, c_ulonglong, c_void_p, c_int, wintypes

CLOSE, LOGOFF, SHUTDOWN = 2, 5, 6           # why a program is told to end
KILL_ON_CLOSE, LIMITS = 0x2000, 9           # of a job, which is a group of programs
_kept = []                                  # what must stay alive as long as this program


class _Basic(ctypes.Structure):
    _fields_ = [("process_time", c_int64), ("job_time", c_int64), ("flags", wintypes.DWORD), ("smallest", c_size_t), ("largest", c_size_t),
                ("processes", wintypes.DWORD), ("affinity", c_size_t), ("priority", wintypes.DWORD), ("scheduling", wintypes.DWORD)]


class _Limits(ctypes.Structure):
    _fields_ = [("basic", _Basic), ("io", c_ulonglong * 6), ("process_memory", c_size_t), ("job_memory", c_size_t),
                ("process_peak", c_size_t), ("job_peak", c_size_t)]


def _kernel():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.CreateJobObjectW.argtypes = c_void_p, wintypes.LPCWSTR
    kernel.SetInformationJobObject.argtypes = wintypes.HANDLE, c_int, c_void_p, wintypes.DWORD
    kernel.AssignProcessToJobObject.argtypes = wintypes.HANDLE, wintypes.HANDLE
    return kernel


def tie(process):
    """End this program when ours ends, however that happens. Left behind, rtl_tcp would keep the receiver to itself."""
    kernel = _kernel()
    limits = _Limits()
    limits.basic.flags = KILL_ON_CLOSE
    job = kernel.CreateJobObjectW(None, None)
    if not (job and kernel.SetInformationJobObject(job, LIMITS, ctypes.byref(limits), ctypes.sizeof(limits))
            and kernel.AssignProcessToJobObject(job, int(process._handle))):
        raise ctypes.WinError(ctypes.get_last_error())
    _kept.append(job)


def before_closing(stop, stopped):
    """When the window is closed, set `stop`, and hold Windows off until `stopped` is set. It waits for about 5 seconds."""
    @ctypes.WINFUNCTYPE(c_int, wintypes.DWORD)
    def told(why):
        if why not in (CLOSE, LOGOFF, SHUTDOWN):
            return 0
        stop.set()
        stopped.wait(4.5)
        return 1

    _kept.append(told)
    ctypes.windll.kernel32.SetConsoleCtrlHandler(told, 1)
