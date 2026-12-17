"""How far a building block in its own process is held in (docs/adr/0003, decisions 6 and 7).

Level A, on every system: a minimal environment, the block's folder as working directory, a memory cap and
kill-on-exit (a Windows Job Object; on POSIX setrlimit in the host itself and a process group of its own).
Level B, on Linux with Landlock: the host restricts itself before it imports the block – read-only access to the
block's folder and Python's own files, nothing of AMPI's data folder, TCP only with the permission "network".

AMPI works out the rules (it knows the data folder; the block never learns where it is) and the host applies them to
itself. Landlock always restricts the calling process, which is why the host, AMPI's own code, does it before a single
line of the block runs.
"""

from __future__ import annotations

import ctypes
import logging
import os
import struct
import sys
import sysconfig
from pathlib import Path

log = logging.getLogger(__name__)

MEMORY_LIMIT_MB = 2048          # Windows: committed memory of the host process
ADDRESS_SPACE_LIMIT_MB = 4096   # POSIX: address space (larger: Python and its threads reserve more than they use)

# Level B: what a host may read besides its own folder and Python's files, if it exists
SYSTEM_DIRS = ("/usr", "/lib", "/lib32", "/lib64", "/etc/ssl", "/etc/pki", "/etc/ca-certificates",
               "/etc/alternatives", "/etc/ld.so.conf.d")
SYSTEM_FILES = ("/etc/resolv.conf", "/etc/hosts", "/etc/nsswitch.conf", "/etc/gai.conf", "/etc/host.conf",
                "/etc/services", "/etc/protocols", "/etc/localtime", "/etc/ld.so.cache", "/etc/ld.so.conf",
                "/etc/mime.types", "/etc/passwd", "/etc/group")
DEVICE_FILES = ("/dev/null", "/dev/zero", "/dev/urandom", "/dev/random")

# Landlock (linux/landlock.h): the system calls have the same numbers on every architecture
_SYS_CREATE_RULESET, _SYS_ADD_RULE, _SYS_RESTRICT_SELF = 444, 445, 446
_CREATE_RULESET_VERSION = 1
_RULE_PATH_BENEATH = 1
_PR_SET_NO_NEW_PRIVS = 38
_PR_SET_PDEATHSIG = 1
FS_EXECUTE, FS_WRITE_FILE, FS_READ_FILE, FS_READ_DIR = 1 << 0, 1 << 1, 1 << 2, 1 << 3
FS_TRUNCATE, FS_IOCTL_DEV = 1 << 14, 1 << 15
NET_BIND_TCP, NET_CONNECT_TCP = 1 << 0, 1 << 1
SCOPE_ABSTRACT_UNIX_SOCKET, SCOPE_SIGNAL = 1 << 0, 1 << 1


def _fs_rights(abi: int) -> int:
    """Every file system right this Landlock version knows: all of them are handled, so all are denied unless a
    rule allows them."""
    rights = (1 << 13) - 1                  # ABI 1: execute … make_sym
    if abi >= 2:
        rights |= 1 << 13                   # refer
    if abi >= 3:
        rights |= FS_TRUNCATE
    if abi >= 5:
        rights |= FS_IOCTL_DEV
    return rights


class _RulesetAttr(ctypes.Structure):
    _fields_ = [("handled_access_fs", ctypes.c_uint64), ("handled_access_net", ctypes.c_uint64),
                ("scoped", ctypes.c_uint64)]


def _libc():
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    libc.prctl.restype = ctypes.c_int
    return libc


def landlock_abi() -> int:
    """The Landlock version of this kernel, 0 when there is none (not Linux, too old, or switched off)."""
    if not sys.platform.startswith("linux"):
        return 0
    try:
        version = _libc().syscall(ctypes.c_long(_SYS_CREATE_RULESET), None, ctypes.c_size_t(0),
                                  ctypes.c_uint32(_CREATE_RULESET_VERSION))
    except (OSError, AttributeError):
        return 0
    return max(0, int(version))


def system_level() -> dict:
    """What this system offers a building block in its own process, for the settings page."""
    abi = landlock_abi()
    return {"system": sys.platform, "level": "B" if abi else "A", "landlock_abi": abi, "network": abi >= 4}


def minimal_env() -> dict[str, str]:
    """The environment of a host: enough for Python to run, nothing of AMPI (AMPI_DATA would name the data folder)
    and nothing of the user (HOME, tokens in variables)."""
    keep = ["PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL",
            "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE"]
    env = {name: os.environ[name] for name in keep if os.environ.get(name)}
    env.update(PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
    return env


def _inside(path: Path, folder: Path) -> bool:
    try:
        path.relative_to(folder)
    except ValueError:
        return False
    return True


def _python_dirs() -> list[str]:
    """Where Python and AMPI keep their code: what a host must still read after it restricted itself."""
    from .. import __file__ as ampi_init

    found = [str(Path(ampi_init).parent), sys.prefix, sys.base_prefix, sys.exec_prefix, sys.base_exec_prefix,
             str(Path(sys.executable).parent)]
    meipass = getattr(sys, "_MEIPASS", None)              # a frozen build unpacks its modules there
    if meipass:
        found.append(str(meipass))
    for name in ("stdlib", "platstdlib", "purelib", "platlib"):
        try:
            found.append(sysconfig.get_path(name))
        except KeyError:
            pass
    found.extend(entry for entry in sys.path if entry)
    return found


def landlock_rules(location: str | None, data_dir: Path | None, network: bool) -> dict:
    """The level-B rules for one building block: folders and files it may read, device files it may write, and
    whether TCP stays open. A candidate that holds AMPI's data folder (the repository of an editable install does)
    or the home folder is dropped; the block's own folder may lie inside the data folder, which is the point."""
    data = Path(data_dir).resolve() if data_dir else None
    home = Path.home().resolve()
    own = Path(location).resolve() if location else None
    dirs: list[str] = []
    candidates = ([location] if location else []) + _python_dirs() + list(SYSTEM_DIRS)
    for raw in candidates:
        try:
            path = Path(raw).resolve()
        except (OSError, RuntimeError):
            continue
        if not path.is_dir() or path == Path(path.anchor) or _inside(home, path):
            continue
        if data is not None and _inside(data, path):
            continue                                    # an ancestor of the data folder (or the folder itself)
        if data is not None and _inside(path, data) and path != own:
            continue                                    # another block's folder that an in-process load put on sys.path
        if str(path) not in dirs:
            dirs.append(str(path))
    files = [str(Path(name).resolve()) for name in SYSTEM_FILES if Path(name).is_file()]
    devices = [name for name in DEVICE_FILES if Path(name).exists()]
    return {"read_dirs": dirs, "read_files": files, "devices": devices, "network": bool(network)}


# --- Inside the host: applied to itself before the block is imported ------------------------------------------------

def apply_limits(memory_mb: int = ADDRESS_SPACE_LIMIT_MB) -> dict:
    """Level A in the host: no core files (they would hold what the block saw), an address space cap and, on Linux,
    death with AMPI. Windows gets its cap from the Job Object AMPI puts the host in. Returns what took effect."""
    applied: dict = {"memory_mb": 0}
    if os.name != "posix":
        return applied
    import resource

    try:
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    except (ValueError, OSError):
        pass
    limit = int(memory_mb) * 1024 * 1024
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_AS)
        if hard != resource.RLIM_INFINITY:
            limit = min(limit, hard)
        resource.setrlimit(resource.RLIMIT_AS, (limit, hard if hard != resource.RLIM_INFINITY else limit))
        applied["memory_mb"] = limit // (1024 * 1024)
    except (ValueError, OSError) as exc:          # macOS does not enforce RLIMIT_AS and may refuse it
        log.debug("no address space limit: %s", exc)
    if sys.platform.startswith("linux"):
        import signal

        try:
            _libc().prctl(_PR_SET_PDEATHSIG, int(signal.SIGKILL), 0, 0, 0)
        except (OSError, AttributeError):
            pass
    return applied


def apply_landlock(rules: dict) -> dict:
    """Level B in the host: restricts this process to the rules. Returns the Landlock version that took effect (0:
    none) and whether TCP is limited; never raises, because a host without Landlock still runs, only less held in."""
    abi = landlock_abi()
    if not abi:
        return {"landlock": 0, "network_limited": False, "reason": "Landlock is not available"}
    libc = _libc()
    attr = _RulesetAttr()
    attr.handled_access_fs = _fs_rights(abi)
    size = 8
    network_limited = False
    if abi >= 4 and not rules.get("network"):
        attr.handled_access_net = NET_BIND_TCP | NET_CONNECT_TCP        # handled and never allowed: no TCP at all
        network_limited = True
    if abi >= 4:
        size = 16
    if abi >= 6:
        attr.scoped = SCOPE_ABSTRACT_UNIX_SOCKET | SCOPE_SIGNAL          # no signals to AMPI, no abstract sockets
        size = 24
    ruleset = libc.syscall(ctypes.c_long(_SYS_CREATE_RULESET), ctypes.byref(attr), ctypes.c_size_t(size),
                           ctypes.c_uint32(0))
    if ruleset < 0:
        return {"landlock": 0, "network_limited": False,
                "reason": f"landlock_create_ruleset: {os.strerror(ctypes.get_errno())}"}
    read_dir = FS_EXECUTE | FS_READ_FILE | FS_READ_DIR
    read_file = FS_EXECUTE | FS_READ_FILE
    device = FS_READ_FILE | FS_WRITE_FILE | (FS_TRUNCATE if abi >= 3 else 0) | (FS_IOCTL_DEV if abi >= 5 else 0)
    try:
        added = 0
        for paths, rights in ((rules.get("read_dirs") or [], read_dir), (rules.get("read_files") or [], read_file),
                              (rules.get("devices") or [], device)):
            for path in paths:
                added += _add_path_rule(libc, int(ruleset), str(path), rights)
        if libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
            return {"landlock": 0, "network_limited": False,
                    "reason": f"no_new_privs: {os.strerror(ctypes.get_errno())}"}
        if libc.syscall(ctypes.c_long(_SYS_RESTRICT_SELF), ctypes.c_int(int(ruleset)), ctypes.c_uint32(0)) != 0:
            return {"landlock": 0, "network_limited": False,
                    "reason": f"landlock_restrict_self: {os.strerror(ctypes.get_errno())}"}
    finally:
        os.close(int(ruleset))
    return {"landlock": abi, "network_limited": network_limited, "rules": added}


def _add_path_rule(libc, ruleset: int, path: str, rights: int) -> int:
    """One path_beneath rule; 0 when the path is gone or refuses the rule (a missing file is no reason to fail)."""
    try:
        fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
    except OSError:
        return 0
    try:
        # struct landlock_path_beneath_attr is packed: __u64 allowed_access, __s32 parent_fd – 12 bytes
        rule = ctypes.create_string_buffer(struct.pack("=Qi", rights, fd), 12)
        done = libc.syscall(ctypes.c_long(_SYS_ADD_RULE), ctypes.c_int(ruleset), ctypes.c_int(_RULE_PATH_BENEATH),
                            rule, ctypes.c_uint32(0))
        return 1 if done == 0 else 0
    finally:
        os.close(fd)


# --- Windows: a Job Object AMPI puts each host in -------------------------------------------------------------------

def _kernel32():
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k32.OpenJobObjectW.restype = wintypes.HANDLE
    k32.OpenJobObjectW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    return k32


def _ntdll():
    from ctypes import wintypes

    nt = ctypes.WinDLL("ntdll")
    nt.NtResumeProcess.restype = ctypes.c_long          # NTSTATUS, 0 = success
    nt.NtResumeProcess.argtypes = [wintypes.HANDLE]
    return nt


def join_job(name: str) -> bool:
    """Inside the host on Windows: joins the Job Object AMPI made for it. The host does this itself because the
    process AMPI started may only be a launcher (a venv's python.exe starts the real one), which AMPI's own assignment
    would miss. True when the host is in the job afterwards."""
    if os.name != "nt" or not name:
        return False
    from ctypes import wintypes

    k32 = _kernel32()
    job = k32.OpenJobObjectW(0x0001 | 0x0004, False, name)          # assign process, query
    if not job:
        return False
    try:
        inside = wintypes.BOOL(False)
        if k32.IsProcessInJob(k32.GetCurrentProcess(), job, ctypes.byref(inside)) and inside.value:
            return True
        return bool(k32.AssignProcessToJobObject(job, k32.GetCurrentProcess()))
    finally:
        k32.CloseHandle(job)


class ResumeError(OSError):
    """A process started suspended could not be resumed: it would never run."""


class WindowsJob:
    """Kill-on-close and a memory cap for one host process. AMPI keeps the handle: when AMPI ends, Windows closes it
    and ends the host with everything it started. The job has a random name, so the host can join it (join_job)."""

    _KILL_ON_JOB_CLOSE = 0x2000
    _PROCESS_MEMORY = 0x0100
    _DIE_ON_UNHANDLED_EXCEPTION = 0x0400
    _EXTENDED_LIMIT_INFORMATION = 9
    _PROCESS_SET_QUOTA, _PROCESS_TERMINATE, _PROCESS_SUSPEND_RESUME = 0x0100, 0x0001, 0x0800

    def __init__(self, memory_mb: int | None = None):
        import uuid

        memory_mb = memory_mb or MEMORY_LIMIT_MB
        from ctypes import wintypes

        class Basic(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class Io(ctypes.Structure):
            _fields_ = [(name, ctypes.c_uint64) for name in ("ReadOps", "WriteOps", "OtherOps", "ReadBytes",
                                                             "WriteBytes", "OtherBytes")]

        class Extended(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", Io), ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        k32 = _kernel32()
        self._k32 = k32
        self.name = f"Local\\ampi-plugin-{uuid.uuid4().hex}"
        self.handle = k32.CreateJobObjectW(None, self.name)
        if not self.handle:
            raise OSError(ctypes.get_last_error(), "CreateJobObjectW failed")
        info = Extended()
        info.BasicLimitInformation.LimitFlags = (self._KILL_ON_JOB_CLOSE | self._PROCESS_MEMORY
                                                 | self._DIE_ON_UNHANDLED_EXCEPTION)
        info.ProcessMemoryLimit = int(memory_mb) * 1024 * 1024
        if not k32.SetInformationJobObject(self.handle, self._EXTENDED_LIMIT_INFORMATION, ctypes.byref(info),
                                           ctypes.sizeof(info)):
            error = ctypes.get_last_error()
            self.close()
            raise OSError(error, "SetInformationJobObject failed")
        self.memory_mb = int(memory_mb)

    def assign(self, pid: int, resume: bool = False) -> None:
        """Puts a process into the job. With resume, the process was started suspended (CREATE_SUSPENDED) and runs
        only now: whatever it starts is then in the job from the start. Without that, a venv's python.exe (a launcher)
        may have started the real interpreter before it joined, and when AMPI itself runs in a job of its own (a
        terminal, a scheduler, a service manager) Windows lets that interpreter join no other job later: the block
        would run without its memory cap. An error from the assignment is raised after the process was resumed."""
        access = self._PROCESS_SET_QUOTA | self._PROCESS_TERMINATE | (self._PROCESS_SUSPEND_RESUME if resume else 0)
        process = self._k32.OpenProcess(access, False, int(pid))
        if not process:                         # a suspended process that cannot be opened cannot be resumed either
            raise (ResumeError if resume else OSError)(ctypes.get_last_error(), "OpenProcess failed")
        try:
            assigned = bool(self._k32.AssignProcessToJobObject(self.handle, process))
            error = 0 if assigned else ctypes.get_last_error()
            # Python closes the main thread's handle, so the whole process is resumed (as psutil does it)
            status = _ntdll().NtResumeProcess(process) if resume else 0
            if status != 0:
                raise ResumeError(status & 0xFFFFFFFF, f"NtResumeProcess failed (NTSTATUS 0x{status & 0xFFFFFFFF:08X})")
            if not assigned:
                raise OSError(error, "AssignProcessToJobObject failed")
        finally:
            self._k32.CloseHandle(process)

    def terminate(self) -> None:
        if self.handle:
            self._k32.TerminateJobObject(self.handle, 1)

    def close(self) -> None:
        """Closing the last handle ends every process still in the job."""
        if self.handle:
            self._k32.CloseHandle(self.handle)
            self.handle = None
