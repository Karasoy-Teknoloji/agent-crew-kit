#!/usr/bin/env python3
"""local_process: who is at the other end, and only-me files, on Linux and Windows with the standard library alone.

A helper that listens on 127.0.0.1 asks: which process of this user is that connection (peer_pid) or listens on a port (listener_pid), is a process still the same one (pid_start: a
pid is reused), which agent session or shell does a process belong to (claude_pid), and who can read a file (only_me). Linux answers from /proc
and the mode bits, Windows from its own API through ctypes. An answer that cannot be had is 0, None or "", never a guess.

What a side passes: `chain` (the pids of the shells above a Git Bash entry point, nearest first, which that entry point writes: an MSYS fork and
exec leaves a dead parent pid), `wrapper` (cmd_wrapper("<name>"): the pattern of a cmd.exe that runs only that .cmd file), and, where it has names
of its own for them, its functions at call time (`windows`, `processes`, `began`, `command_line`, `process_sid`; without them the ones of this
module), so a layer that replaces one of its names changes what runs here.

pid_start and run_state.process_begin read the same field for two questions. process_begin compares a record with a process and answers None for
"not comparable"; here None means "no such process", so it also covers Windows, and a process whose /proc entry cannot be read as text has no
start."""
import os
import re
import socket
import struct
import sys

WINDOWS = os.name == "nt"

if WINDOWS:
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _adv = ctypes.WinDLL("advapi32", use_last_error=True)
    _iph = ctypes.WinDLL("iphlpapi")
    _nt = ctypes.WinDLL("ntdll")
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _k32.GetCurrentProcess.restype = wintypes.HANDLE
    _k32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    _k32.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
    _k32.LocalFree.argtypes = (ctypes.c_void_p,)
    _k32.ReadProcessMemory.argtypes = (wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t))
    _nt.NtQueryInformationProcess.argtypes = (wintypes.HANDLE, wintypes.ULONG, ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG))
    _k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _k32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    _adv.OpenProcessToken.argtypes = (wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE))
    _adv.GetTokenInformation.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
    _adv.ConvertSidToStringSidW.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
    _adv.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = (
        wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p)
    _adv.GetSecurityDescriptorDacl.argtypes = (ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL), ctypes.POINTER(ctypes.c_void_p),
                                               ctypes.POINTER(wintypes.BOOL))
    _adv.SetNamedSecurityInfoW.restype = wintypes.DWORD
    _adv.SetNamedSecurityInfoW.argtypes = (wintypes.LPWSTR, ctypes.c_int, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p,
                                           ctypes.c_void_p, ctypes.c_void_p)
    _INVALID = ctypes.c_void_p(-1).value  # INVALID_HANDLE_VALUE

    class _PROC(ctypes.Structure):  # PROCESSENTRY32W
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", ctypes.c_wchar * 260)]
    _k32.Process32FirstW.argtypes = _k32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_PROC))

    class _PBI(ctypes.Structure):  # PROCESS_BASIC_INFORMATION
        _fields_ = [("Reserved1", ctypes.c_void_p), ("PebBaseAddress", ctypes.c_void_p), ("Reserved2", ctypes.c_void_p * 2),
                    ("UniqueProcessId", ctypes.c_void_p), ("Reserved3", ctypes.c_void_p)]

_SID = []


def win_sid():
    """String SID of the user this process runs as (TokenUser), never a name: a name can be ambiguous across domains."""
    if _SID:
        return _SID[0]
    tok = wintypes.HANDLE()
    if not _adv.OpenProcessToken(_k32.GetCurrentProcess(), 0x0008, ctypes.byref(tok)):  # TOKEN_QUERY
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        n = wintypes.DWORD()
        _adv.GetTokenInformation(tok, 1, None, 0, ctypes.byref(n))  # TokenUser: ask for the size first
        buf = ctypes.create_string_buffer(n.value)
        if not _adv.GetTokenInformation(tok, 1, buf, n, ctypes.byref(n)):
            raise ctypes.WinError(ctypes.get_last_error())
        text = ctypes.c_void_p()
        if not _adv.ConvertSidToStringSidW(ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.byref(text)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            _SID.append(ctypes.wstring_at(text.value))
        finally:
            _k32.LocalFree(text)
    finally:
        _k32.CloseHandle(tok)
    return _SID[0]


def win_process_sid(pid):
    """String SID (TokenUser) of process `pid`, or None when it cannot be read (no access, gone): the caller treats that as a stranger."""
    h = _k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        tok = wintypes.HANDLE()
        if not _adv.OpenProcessToken(h, 0x0008, ctypes.byref(tok)):  # TOKEN_QUERY
            return None
        try:
            n = wintypes.DWORD()
            _adv.GetTokenInformation(tok, 1, None, 0, ctypes.byref(n))
            buf = ctypes.create_string_buffer(max(n.value, 1))
            if not _adv.GetTokenInformation(tok, 1, buf, n, ctypes.byref(n)):
                return None
            text = ctypes.c_void_p()
            if not _adv.ConvertSidToStringSidW(ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.byref(text)):
                return None
            try:
                return ctypes.wstring_at(text.value)
            finally:
                _k32.LocalFree(text)
        finally:
            _k32.CloseHandle(tok)
    finally:
        _k32.CloseHandle(h)


def win_only_me(path, folder):
    """A protected DACL with ONE entry, full control for the current user (no SYSTEM, Administrators or inherited entries). On a
    directory the entry is inheritable, and SetNamedSecurityInfo carries it to what already is inside."""
    sd = ctypes.c_void_p()
    sddl = f"D:P(A;{'OICI' if folder else ''};FA;;;{win_sid()})"
    if not _adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ctypes.byref(sd), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        var, dacl, default = wintypes.BOOL(), ctypes.c_void_p(), wintypes.BOOL()
        if not _adv.GetSecurityDescriptorDacl(sd, ctypes.byref(var), ctypes.byref(dacl), ctypes.byref(default)):
            raise ctypes.WinError(ctypes.get_last_error())
        # SE_FILE_OBJECT; DACL_SECURITY_INFORMATION | PROTECTED_DACL_SECURITY_INFORMATION
        r = _adv.SetNamedSecurityInfoW(str(path), 1, 0x00000004 | 0x80000000, None, None, dacl, None)
        if r:
            raise ctypes.WinError(r)
    finally:
        _k32.LocalFree(sd)


def win_start(pid):
    """Creation time of a RUNNING process (FILETIME as text); None when it does not exist or has exited (a handle can still be
    opened on an exited process that someone holds open, so the exit code is checked too)."""
    try:
        h = _k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    except (ValueError, TypeError, OverflowError, ctypes.ArgumentError):
        return None
    if not h:
        return None
    try:
        code, t = wintypes.DWORD(), [wintypes.FILETIME() for _ in range(4)]
        if not _k32.GetExitCodeProcess(h, ctypes.byref(code)) or code.value != 259:  # STILL_ACTIVE
            return None
        if not _k32.GetProcessTimes(h, *[ctypes.byref(x) for x in t]):
            return None
        return str(t[0].dwHighDateTime << 32 | t[0].dwLowDateTime)
    finally:
        _k32.CloseHandle(h)


def win_processes():
    """{pid: (parent pid, exe name)} of every process (one Toolhelp snapshot)."""
    h = _k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if h in (None, _INVALID):
        return {}
    try:
        e, out = _PROC(), {}
        e.dwSize = ctypes.sizeof(_PROC)
        ok = _k32.Process32FirstW(h, ctypes.byref(e))
        while ok:
            out[e.th32ProcessID] = (e.th32ParentProcessID, e.szExeFile)
            ok = _k32.Process32NextW(h, ctypes.byref(e))
        return out
    finally:
        _k32.CloseHandle(h)


def win_command_line(pid):
    """The command line of a process of the same user: NtQueryInformationProcess -> PEB -> RTL_USER_PROCESS_PARAMETERS.CommandLine
    (x64 offsets), read with ReadProcessMemory. '' when it cannot be read (other session, 32-bit target, ...)."""
    if ctypes.sizeof(ctypes.c_void_p) != 8:
        return ""
    h = _k32.OpenProcess(0x1000 | 0x0010, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_VM_READ
    if not h:
        return ""
    try:
        def read(address, n):
            buf, got = ctypes.create_string_buffer(n), ctypes.c_size_t(0)
            if not _k32.ReadProcessMemory(h, ctypes.c_void_p(address), buf, n, ctypes.byref(got)) or got.value != n:
                raise OSError("ReadProcessMemory")
            return buf.raw
        pbi, ret = _PBI(), wintypes.ULONG(0)
        if _nt.NtQueryInformationProcess(h, 0, ctypes.byref(pbi), ctypes.sizeof(pbi), ctypes.byref(ret)) != 0 or not pbi.PebBaseAddress:
            return ""
        params = int.from_bytes(read(pbi.PebBaseAddress + 0x20, 8), "little")  # PEB.ProcessParameters
        us = read(params + 0x70, 16)  # ProcessParameters.CommandLine (UNICODE_STRING)
        size, address = int.from_bytes(us[:2], "little"), int.from_bytes(us[8:16], "little")
        return read(address, size).decode("utf-16-le", "replace") if size and address else ""
    except OSError:
        return ""
    finally:
        _k32.CloseHandle(h)


def win_parent(table, p, began=None):
    """Parent pid of `p` in `table` (win_processes), or None. Windows keeps the parent pid of a parent that has exited and reuses pids, so a
    "parent" that is gone or started after its child is not the real parent."""
    began = began or win_start
    up = table[p][0] if p in table else 0
    if not up or up == p:
        return None
    child, parent = began(p), began(up)
    return None if child is None or parent is None or int(parent) > int(child) else up


def win_claude(table, p, began=None):
    """The nearest claude.exe: `p` itself or above it, or None."""
    for _ in range(40):
        if p is None:
            return None
        if p in table and table[p][1].lower() == "claude.exe":
            return p
        p = win_parent(table, p, began)
    return None


def cmd_wrapper(name):
    """The pattern of a cmd.exe command line that runs only the entry point `name`(.cmd): PowerShell and CreateProcess start a .cmd as
    `cmd.exe /c ""...\\name.cmd" args"`, a cmd window runs one side of a pipe as `cmd.exe  /S /D /c" name args"`."""
    return re.compile(r'''\s/c(?=["\s]).*(?:^|[\\/"\s])%s(?:\.cmd)?(?=["\s]|$)''' % re.escape(name), re.I | re.S)


def win_shell(table, me, wrapper=None, began=None, command_line=None):
    """The shell this command was typed in, for a process without a claude above it: the parent, except that the processes that live only as
    long as one call are passed over, because a label made from their pid would change with every call: the venv's python.exe launcher and the
    cmd.exe that `wrapper` matches. An interactive cmd window runs the .cmd itself and is the shell."""
    p = win_parent(table, me, began)
    if p is None:
        return None
    if sys.prefix != sys.base_prefix and p in table and table[p][1].lower() == os.path.basename(sys.executable).lower():
        p = win_parent(table, p, began) or p
    if wrapper and p in table and table[p][1].lower() == "cmd.exe" and wrapper.search((command_line or win_command_line)(p)):
        p = win_parent(table, p, began) or p
    return p


def win_claude_pid(of=None, chain="", wrapper=None, processes=None, began=None, command_line=None):
    """claude_pid on Windows. For this process: the nearest claude.exe; else the claude.exe above the shells of `chain`; else the shell it was
    typed in."""
    began, line_of = began or win_start, command_line or win_command_line
    table = (processes or win_processes)()
    c = win_claude(table, of or os.getpid(), began)
    if c or of:
        return c
    me, shells = began(os.getpid()), []
    for x in chain.split()[:40]:
        t = began(x) if x.isdigit() else None
        if t is None or me is None or int(t) > int(me):  # gone, or a reused pid: the rest is not ours to trust
            break
        shells.append(int(x))
    for p in shells:
        c = win_claude(table, p, began)
        if c:
            return c
    # a subshell (`$(name args | tail -1)`) is a fork with its shell's own command line and ends with the call: pass over it
    while len(shells) > 1 and (line := line_of(shells[0])) and line == line_of(shells[1]):
        shells.pop(0)
    return (shells[0] if shells else win_shell(table, os.getpid(), wrapper, began, line_of)) or os.getppid()


def win_peer_pid(peer, local=None, process_sid=None):
    """pid owning the local TCP connection 127.0.0.1:peer -> 127.0.0.1:local, without `local` the one listening on 127.0.0.1:peer (GetExtendedTcpTable, TCP_TABLE_OWNER_PID_ALL). 0 when
    not found or not owned by this user. The row is matched by the CLIENT's port, so the server's own end of the connection never answers."""
    n = wintypes.DWORD(0)
    for _ in range(5):
        buf = ctypes.create_string_buffer(max(n.value, 4))
        r = _iph.GetExtendedTcpTable(buf, ctypes.byref(n), False, socket.AF_INET, 5, 0)
        if r == 0:
            break
        if r != 122:  # ERROR_INSUFFICIENT_BUFFER: the table grew, ask again
            return 0
    else:
        return 0
    loop_addr = socket.inet_aton("127.0.0.1")
    for i in range(struct.unpack_from("<I", buf, 0)[0]):  # MIB_TCPROW_OWNER_PID: state, local addr/port, remote addr/port, pid
        state, laddr, lp, ra, rp, pid = struct.unpack_from("<6I", buf, 4 + 24 * i)
        if (struct.pack("<I", laddr), socket.ntohs(lp & 0xFFFF)) != (loop_addr, peer):
            continue
        if state == 2 if local is None else (struct.pack("<I", ra), socket.ntohs(rp & 0xFFFF)) == (loop_addr, local):   # 2: MIB_TCP_STATE_LISTEN
            return pid if (process_sid or win_process_sid)(pid) == win_sid() else 0  # another local user's process is nobody (Linux: uid filter)
    return 0


def only_me(path, folder=False, windows=WINDOWS):
    """Only the owner can read `path`: 0700 (directory) / 0600 (file) on POSIX; on Windows (no mode bits) a DACL with only the current user
    (win_only_me)."""
    if windows:
        win_only_me(path, folder)
    else:
        os.chmod(path, 0o700 if folder else 0o600)


def _stat(pid):
    """The fields of /proc/<pid>/stat behind the name in brackets, which may hold blanks and brackets itself: [1] parent pid, [19] start."""
    with open(f"/proc/{pid}/stat", encoding="utf-8") as f:
        return f.read().rsplit(")", 1)[1].split()


def pid_start(pid, windows=WINDOWS, began=None):
    """The start of process `pid` as text, to tell it from a later one with the same pid: field 22 of /proc/<pid>/stat, or win_start. None when
    the process does not exist."""
    if windows:
        return (began or win_start)(pid)
    try:
        return _stat(int(pid))[19]
    except (OSError, ValueError, IndexError):
        return None


def claude_pid(of=None, chain="", wrapper=None, windows=WINDOWS, processes=None, began=None, command_line=None):
    """pid of the nearest `claude` process (the agent session): above this process, or process `of` itself or above it (None when there is none);
    for this process, if there is none, the shell it was typed in (the parent process; Windows: win_shell)."""
    if windows:
        return win_claude_pid(of, chain, wrapper, processes, began, command_line)
    p = of or os.getpid()
    for _ in range(40):
        try:
            up = int(_stat(p)[1])
            with open(f"/proc/{p}/comm", encoding="utf-8") as f:
                name = f.read().strip()
        except (OSError, ValueError, IndexError):
            break
        if name == "claude":
            return p
        if up <= 1:
            break
        p = up
    return None if of else os.getppid()


def _socket_inode(near, far=None):
    """The inode of the socket at 127.0.0.1:`near` that is connected to 127.0.0.1:`far` or, without `far`, listens there; "0" when there is none or it is being closed."""
    wanted = [f"0100007F:{near:04X}", "00000000:0000" if far is None else f"0100007F:{far:04X}"]
    with open("/proc/net/tcp", encoding="ascii") as f:
        return next((s[9] for s in map(str.split, f.readlines()[1:]) if s[1:3] == wanted), "0")


def _socket_owner(inode):
    """pid of the process of this user that holds the socket with this inode, or 0."""
    target, uid = f"socket:[{inode}]", os.getuid()
    for p in filter(str.isdigit, os.listdir("/proc")):
        try:
            if os.stat(f"/proc/{p}").st_uid != uid:
                continue
            fds = os.listdir(f"/proc/{p}/fd")
        except OSError:  # process gone or not ours
            continue
        for fd in fds:
            try:
                if os.readlink(f"/proc/{p}/fd/{fd}") == target:
                    return int(p)
            except OSError:  # this fd closed since listdir (busy process): skip it, keep scanning the rest
                continue
    return 0


def listener_pid(port, windows=WINDOWS, process_sid=None):
    """pid of the process of this user that listens on 127.0.0.1:`port`. 0 when there is none, None when this system cannot tell."""
    if windows:
        return win_peer_pid(port, None, process_sid)
    try:
        inode = _socket_inode(port)
    except OSError:
        return None
    return _socket_owner(inode) if inode != "0" else 0


def peer_pid(w, windows=WINDOWS, process_sid=None):
    """pid of the local TCP client behind the asyncio writer `w` (/proc/net/tcp + /proc/<pid>/fd, or win_peer_pid). 0 when not found, not a
    process of this user, or when the two ends are not both 127.0.0.1."""
    try:
        (peer_host, peer), (local_host, local) = w.get_extra_info("peername"), w.get_extra_info("sockname")
        if (peer_host, local_host) != ("127.0.0.1", "127.0.0.1"):
            return 0
        if windows:
            return win_peer_pid(peer, local, process_sid)
        inode = _socket_inode(peer, local)
        return _socket_owner(inode) if inode != "0" else 0
    except (OSError, TypeError, IndexError, ValueError):
        return 0
