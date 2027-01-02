"""kit_core/local_process.py: the lookups on the machine that runs them, and both sides of every check with made-up answers of /proc and of the
Windows API, which run on every system. Nothing here ends a process that it did not start.
Run: python3 -I -m unittest discover -s tools/kit_core/tests -p 'test_core_local_process.py'"""
import contextlib
import ctypes
import importlib.util
import io
import os
import re
import socket
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")))
from kit_core import local_process as lp  # noqa: E402

NT = os.name == "nt"
ANSWERS = unittest.skipUnless(NT or os.path.isdir("/proc"), "this system has neither /proc nor the Windows API: every answer is empty")
ME = "S-1-5-21-1-2-3-1001"
OTHER = "S-1-5-21-1-2-3-9999"


class Writer:
    """The two answers of an asyncio StreamWriter that peer_pid asks for."""

    def __init__(self, peer, here):
        self.names = {"peername": peer, "sockname": here}

    def get_extra_info(self, name):
        return self.names[name]


# ------------------------------------------------------------------ this machine
class Here(unittest.TestCase):
    def child(self):
        p = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
        self.addCleanup(p.wait)
        self.addCleanup(p.stdin.close)
        return p

    def connection(self):
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        client = socket.create_connection(server.getsockname())
        accepted, _ = server.accept()
        self.addCleanup(lambda: [x.close() for x in (client, accepted, server)])
        return client, accepted

    @ANSWERS
    def test_the_start_of_a_running_process_is_stable_and_an_exited_one_has_none(self):
        me = lp.pid_start(os.getpid())
        self.assertTrue(me and me.isdigit(), me)
        self.assertEqual(lp.pid_start(str(os.getpid())), me)
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        self.assertIsNone(lp.pid_start(p.pid), "also while a handle to it is still open")
        for odd in (0, 2 ** 40, "x"):
            self.assertIsNone(lp.pid_start(odd), odd)

    def test_a_process_always_has_somebody_above_it(self):
        self.assertGreater(lp.claude_pid(), 0)

    @ANSWERS
    def test_the_client_of_a_connection_is_found(self):
        _, accepted = self.connection()
        self.assertEqual(lp.peer_pid(Writer(accepted.getpeername(), accepted.getsockname())), os.getpid())

    @ANSWERS
    def test_the_listener_of_a_port_is_found(self):
        _, accepted = self.connection()
        self.assertEqual(lp.listener_pid(accepted.getsockname()[1]), os.getpid())
        with socket.socket() as bound, socket.socket() as wide:
            bound.bind(("127.0.0.1", 0))
            self.assertEqual(lp.listener_pid(bound.getsockname()[1]), 0, "bound, but nobody listens")
            wide.bind(("127.0.0.2", 0))
            wide.listen(1)
            self.assertEqual(lp.listener_pid(wide.getsockname()[1]), 0, "another address")

    def test_only_me(self):
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "f")
            open(f, "w").close()
            lp.only_me(f)
            lp.only_me(d, folder=True)
            if not NT:
                self.assertEqual((os.stat(f).st_mode & 0o777, os.stat(d).st_mode & 0o777), (0o600, 0o700))
            with open(f, encoding="utf-8") as g:
                self.assertEqual(g.read(), "", "the owner still reads it")

    @unittest.skipUnless(NT, "Windows API")
    def test_windows_a_connection_of_another_user_is_nobody(self):
        client, accepted = self.connection()
        ports = client.getsockname()[1], accepted.getsockname()[1]
        self.assertEqual(lp.win_process_sid(os.getpid()), lp.win_sid())
        self.assertEqual(lp.win_peer_pid(*ports), os.getpid())
        for sid in (OTHER, None):
            self.assertEqual(lp.win_peer_pid(*ports, process_sid=lambda pid: sid), 0, sid)

    @unittest.skipUnless(NT, "Windows API")
    def test_windows_command_line_and_process_table(self):
        p = self.child()
        self.assertIn("-c", lp.win_command_line(p.pid))
        self.assertEqual(lp.win_processes()[p.pid][0], os.getpid())


# ------------------------------------------------------------------ /proc
class Proc(unittest.TestCase):
    """A made-up /proc: {path: bytes}. A path that is not there raises FileNotFoundError."""

    def setUp(self):
        self.files, self.links, self.uids, self.me = {}, {}, {}, 500

    def process(self, pid, up, name=b"sh", start="77", uid=1000):
        self.files[f"/proc/{pid}/stat"] = b"%d (%s) S %d " % (pid, name, up) + b" ".join(b"%d" % n for n in range(3, 20)) + f" {start} 21 22\n".encode()
        self.files[f"/proc/{pid}/comm"] = name + b"\n"
        self.uids[str(pid)] = uid

    def open(self, path, encoding=None):
        if path not in self.files:
            raise FileNotFoundError(path)
        return io.TextIOWrapper(io.BytesIO(self.files[path]), encoding=encoding)

    def listdir(self, path="."):
        if path == "/proc":
            return ["net", "self"] + list(self.uids)
        if path in self.links:
            return list(self.links[path])
        raise PermissionError(path)

    def readlink(self, path):
        folder, fd = path.rsplit("/", 1)
        if self.links[folder][fd] is None:
            raise FileNotFoundError(path)
        return self.links[folder][fd]

    def stat(self, path):
        pid = path[len("/proc/"):]
        if self.uids[pid] is None:
            raise FileNotFoundError(path)
        return mock.Mock(st_uid=self.uids[pid])

    @contextlib.contextmanager
    def proc(self):
        with mock.patch.object(lp, "open", self.open, create=True), mock.patch.object(lp, "os", mock.Mock(
                listdir=self.listdir, stat=self.stat, readlink=self.readlink, getuid=lambda: 1000, getpid=lambda: self.me, getppid=lambda: 499)):
            yield

    def claude(self, of=None):
        with self.proc():
            return lp.claude_pid(of, windows=False)

    def start(self, pid):
        with self.proc():
            return lp.pid_start(pid, windows=False)

    def test_start_is_field_22_behind_the_last_bracket(self):
        self.process(7, 1, b"a) S 1 (b", start="4711")
        self.assertEqual((self.start(7), self.start("7")), ("4711", "4711"))

    def test_no_certain_answer_is_no_start(self):
        self.files["/proc/8/stat"] = b"8 (short) S 1 2\n"
        self.files["/proc/9/stat"] = b""
        self.process(10, 1, b"cut \xc5")
        for pid in (6, 8, 9, 10, "x"):
            self.assertIsNone(self.start(pid), pid)

    def test_the_nearest_claude_is_the_process_itself_or_one_above_it(self):
        for pid, up, name in ((500, 400, b"python3"), (400, 300, b"claude"), (300, 200, b"bash"), (200, 150, b"claude"), (150, 1, b"systemd")):
            self.process(pid, up, name)
        self.assertEqual([self.claude(p) for p in (None, 500, 400, 300, 200, 150)], [400, 400, 400, 200, 200, None])
        self.files["/proc/400/comm"] = b"claude-x\n"
        self.assertEqual(self.claude(), 200)

    def test_without_a_claude_it_is_the_parent_or_for_an_asked_process_nothing(self):
        self.process(500, 400)
        self.process(400, 1)
        self.process(1, 0, b"claude")
        self.assertEqual((self.claude(), self.claude(400)), (499, None), "the first process of the machine is not a session")
        del self.files["/proc/400/comm"]
        self.assertEqual((self.claude(), self.claude(500), self.claude(9)), (499, None, None))
        self.files["/proc/400/stat"] = b"400 (x) S up\n"
        self.assertIsNone(self.claude(500))
        self.files["/proc/400/stat"] = b""
        self.assertIsNone(self.claude(500))
        self.process(500, 3)
        self.process(3, 1, b"claude")
        self.assertEqual(self.claude(), 3, "only the first process is left out")

    def test_the_walk_ends(self):
        for pid in range(1000, 1060):
            self.process(pid, pid + 1)
        self.process(1060, 1, b"claude")
        self.assertEqual((self.claude(1021), self.claude(1020)), (1060, None), "40 processes, the asked one included")

    TCP = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"

    def peer(self, writer=None):
        with self.proc():
            return lp.peer_pid(writer or Writer(("127.0.0.1", 0x1234), ("127.0.0.1", 0xABCD)), windows=False)

    def tcp(self, *rows):
        self.files["/proc/net/tcp"] = (self.TCP + "".join(f"   {n}: {a} {b} 01 0:0 0:0 0 1000 0 {inode} 1\n" for n, (a, b, inode) in enumerate(rows))).encode()

    def test_the_peer_is_the_process_that_holds_the_clients_end(self):
        server = ("0100007F:ABCD", "0100007F:1234", "11")
        self.tcp(server, ("0100007F:1234", "0200007F:ABCD", "12"), ("0100007F:1233", "0100007F:ABCD", "12"), ("0100007F:1234", "0100007F:ABCD", "13"))
        self.process(60, 1)
        self.process(61, 1)
        self.links = {"/proc/60/fd": {"3": "socket:[11]", "4": "socket:[12]"}, "/proc/61/fd": {"0": "/dev/null", "5": None, "6": "socket:[13]"}}
        self.assertEqual(self.peer(), 61, "not the server's own end, not another client of it, and a descriptor closed meanwhile does not end the search")
        del self.links["/proc/60/fd"]
        self.assertEqual(self.peer(), 61, "a process that cannot be read does not end it either")

    def test_who_cannot_be_told_is_nobody(self):
        mine = ("0100007F:1234", "0100007F:ABCD", "13")
        self.tcp(mine)
        self.process(61, 1)
        self.links = {"/proc/61/fd": {"6": "socket:[13]"}}
        self.assertEqual(self.peer(), 61)
        for name in (None, (), ("127.0.0.1", "x")):
            self.assertEqual(self.peer(Writer(name, ("127.0.0.1", 0xABCD))), 0, name)
        for hosts in (("127.0.0.2", "127.0.0.1"), ("127.0.0.1", "127.0.0.2"), ("::1", "::1"), ("", "")):
            self.assertEqual(self.peer(Writer((hosts[0], 0x1234), (hosts[1], 0xABCD))), 0, hosts)
        self.assertEqual(self.peer(Writer(("127.0.0.1", 0x1234, 0, 0), ("127.0.0.1", 0xABCD))), 0)
        self.uids["61"] = 1001
        self.assertEqual(self.peer(), 0, "a process of another user")
        self.uids["61"] = None
        self.assertEqual(self.peer(), 0, "gone")
        self.uids["61"] = 1000
        self.links["/proc/61/fd"]["6"] = "socket:[0]"
        self.tcp(mine[:2] + ("0",))
        self.assertEqual(self.peer(), 0, "a connection that is being closed has inode 0")
        for rows in ((), (("0100007F:1235",) + mine[1:],), ((mine[0], "0100007F:ABCE", "13"),)):
            self.tcp(*rows)
            self.assertEqual(self.peer(), 0, rows)
        del self.files["/proc/net/tcp"]
        self.assertEqual(self.peer(), 0)

    def test_the_listener_is_the_process_that_holds_the_listening_socket(self):
        listening = ("0100007F:ABCD", "00000000:0000", "14")
        self.tcp(("0100007F:ABCD", "0100007F:1234", "11"), ("00000000:ABCD", "00000000:0000", "12"), ("0100007F:ABCE", "00000000:0000", "12"), listening)
        self.process(60, 1)
        self.process(61, 1)
        self.links = {"/proc/60/fd": {"3": "socket:[11]", "4": "socket:[12]"}, "/proc/61/fd": {"6": "socket:[14]"}}
        with self.proc():
            self.assertEqual((lp.listener_pid(0xABCD, windows=False), lp.listener_pid(0xABCF, windows=False)), (61, 0))
        self.uids["61"] = 1001
        with self.proc():
            self.assertEqual(lp.listener_pid(0xABCD, windows=False), 0, "a process of another user")
        del self.files["/proc/net/tcp"]
        with self.proc():
            self.assertIsNone(lp.listener_pid(0xABCD, windows=False), "this system cannot tell")


# ------------------------------------------------------------------ the Windows API
class Api:
    """kernel32, advapi32, iphlpapi and ntdll with made-up answers. `fail`: the calls that report an error. A handle of process `pid` is pid + 1000,
    its token pid + 5000; `open` counts what has to be closed or freed again. A call with other rights or another kind than it needs fails."""

    def __init__(self):
        self.fail, self.open, self.keep, self.acl = set(), [], [], []
        self.sids, self.code, self.born, self.table = {0: ME, 7: ME}, {7: 259}, {7: 5 << 32 | 9}, []
        self.rows, self.grow, self.tcp_error, self.memory, self.short = [], 0, 0, {}, False

    def handle(self, h):
        self.open.append(h)
        return h

    def OpenProcess(self, access, inherit, pid):
        if pid > 0xFFFFFFFF:
            raise ctypes.ArgumentError("a pid has 32 bits")
        ok = "OpenProcess" not in self.fail and pid in self.sids and access in (0x1000, 0x1010) and not inherit
        self.access = access
        return self.handle(pid + 1000) if ok else None

    def GetCurrentProcess(self):
        return 1000

    def CloseHandle(self, h):
        self.open.remove(getattr(h, "value", h))

    def LocalFree(self, p):
        self.open.remove(p.value)

    def OpenProcessToken(self, h, access, token):
        if "OpenProcessToken" in self.fail or access != 8:
            return 0
        token._obj.value = self.handle(h + 4000)
        return 1

    def GetTokenInformation(self, token, what, buf, size, need):
        if buf is None:
            need._obj.value = 44 if (what, size) == (1, 0) else 0
            return 0
        if "GetTokenInformation" in self.fail or what != 1 or ctypes.sizeof(buf) < 44:
            return 0
        ctypes.memmove(buf, struct.pack("<Q", token.value - 5000 + 1), 8)
        return 1

    def ConvertSidToStringSidW(self, sid, text):
        if "ConvertSidToStringSidW" in self.fail:
            return 0
        self.keep.append(ctypes.create_unicode_buffer(self.sids[sid - 1]))
        text._obj.value = self.handle(ctypes.addressof(self.keep[-1]))
        return 1

    def ConvertStringSecurityDescriptorToSecurityDescriptorW(self, sddl, revision, sd, size):
        if "Convert" in self.fail or revision != 1:
            return 0
        self.acl.append(sddl)
        sd._obj.value = self.handle(77)
        return 1

    def GetSecurityDescriptorDacl(self, sd, there, dacl, default):
        dacl._obj.value = 88
        return 0 if "Dacl" in self.fail else 1

    def SetNamedSecurityInfoW(self, path, kind, what, owner, group, dacl, sacl):
        self.acl.append((path, kind, what, owner, group, dacl.value, sacl))
        return 5 if "Set" in self.fail else 0

    def GetExitCodeProcess(self, h, code):
        code._obj.value = self.code[h - 1000]
        return 0 if "GetExitCodeProcess" in self.fail else 1

    def GetProcessTimes(self, h, born, ended, kernel, user):
        born._obj.dwHighDateTime, born._obj.dwLowDateTime = divmod(self.born[h - 1000], 1 << 32)
        for x in (ended, kernel, user):
            x._obj.dwHighDateTime = 999
        return 0 if "GetProcessTimes" in self.fail else 1

    def CreateToolhelp32Snapshot(self, what, pid):
        return ctypes.c_void_p(-1).value if "Snapshot" in self.fail or (what, pid) != (2, 0) else self.handle(3)

    def Process32FirstW(self, h, e):
        self.left = list(self.table)
        return self.Process32NextW(h, e)

    def Process32NextW(self, h, e):
        if not self.left or not e._obj.dwSize:
            return 0
        e._obj.th32ProcessID, e._obj.th32ParentProcessID, e._obj.szExeFile = self.left.pop(0)
        return 1

    def GetExtendedTcpTable(self, buf, size, order, family, kind, reserved):
        data = struct.pack("<I", len(self.rows)) + b"".join(self.rows)
        if (order, family, kind, reserved) != (False, socket.AF_INET, 5, 0):
            return 87
        if self.tcp_error:
            return self.tcp_error
        if self.grow or size._obj.value < len(data):
            self.grow = max(self.grow - 1, 0)
            size._obj.value = len(data)
            return 122
        ctypes.memmove(buf, data, len(data))
        return 0

    def NtQueryInformationProcess(self, h, what, info, size, got):
        info._obj.PebBaseAddress = self.memory.get("peb")
        return 5 if "NtQuery" in self.fail or what != 0 else 0

    def ReadProcessMemory(self, h, address, buf, n, got):
        data = self.memory.get(address.value, b"") if self.access & 0x10 else b""
        got._obj.value = min(len(data), n) - self.short
        ctypes.memmove(buf, data, min(len(data), n))
        return 1 if data else 0


class Call:
    """A function of Api that takes the `argtypes` and `restype` the module sets."""

    def __init__(self, f):
        self.f = f

    def __call__(self, *a):
        return self.f(*a)


class Windows(unittest.TestCase):
    def setUp(self):
        self.api = api = Api()

        class Dll:
            def __init__(self, name, **kw):
                self.calls = {}

            def __getattr__(self, name):
                return self.calls.setdefault(name, Call(getattr(api, name)))
        for name, value in (("WinDLL", Dll), ("get_last_error", lambda: 5), ("WinError", lambda code=None: PermissionError(code, "no"))):
            p = mock.patch.object(ctypes, name, value, create=True)
            p.start()
            self.addCleanup(p.stop)
        spec = importlib.util.spec_from_file_location("local_process_on_windows", lp.__file__)
        self.m = importlib.util.module_from_spec(spec)
        with mock.patch.object(os, "name", "nt"):
            spec.loader.exec_module(self.m)
        self.addCleanup(lambda: self.assertEqual(api.open, [], "every handle is closed and every buffer freed"))

    def test_the_sid_of_this_user_and_of_a_process(self):
        self.assertTrue(self.m.WINDOWS)
        for name in ("OpenProcessToken", "GetTokenInformation", "ConvertSidToStringSidW"):
            self.api.fail = {name}
            self.assertRaises(PermissionError, self.m.win_sid)
            self.assertIsNone(self.m.win_process_sid(7), name)
        self.api.fail = {"OpenProcess"}
        self.assertIsNone(self.m.win_process_sid(7))
        self.api.fail, self.api.sids[7] = set(), OTHER
        self.assertEqual((self.m.win_sid(), self.m.win_process_sid(7), self.m.win_process_sid(8)), (ME, OTHER, None))
        self.api.sids[0] = OTHER
        self.assertEqual(self.m.win_sid(), ME, "asked once")

    def test_only_me_is_one_protected_entry(self):
        self.m.only_me("f")
        self.m.only_me("d", folder=True)
        self.assertEqual(self.api.acl, [f"D:P(A;;FA;;;{ME})", ("f", 1, 0x80000004, None, None, 88, None),
                                        f"D:P(A;OICI;FA;;;{ME})", ("d", 1, 0x80000004, None, None, 88, None)])
        for name in ("Convert", "Dacl", "Set"):
            self.api.fail = {name}
            self.assertRaises(PermissionError, self.m.only_me, "f")

    def test_the_start_of_a_process_that_runs(self):
        self.assertEqual((self.m.pid_start(7), self.m.pid_start("7")), (str(5 << 32 | 9), str(5 << 32 | 9)))
        for odd in (8, None, "x", 2 ** 40, float("inf")):
            self.assertIsNone(self.m.pid_start(odd), odd)
        for name in ("OpenProcess", "GetExitCodeProcess", "GetProcessTimes"):
            self.api.fail = {name}
            self.assertIsNone(self.m.pid_start(7), name)
        self.api.fail, self.api.code = set(), {7: 0}
        self.assertIsNone(self.m.pid_start(7), "it has exited, somebody still holds it")

    def test_the_table_of_processes(self):
        self.api.table = [(7, 4, "a.exe"), (9, 7, "b.exe")]
        self.assertEqual(self.m.win_processes(), {7: (4, "a.exe"), 9: (7, "b.exe")})
        self.api.fail = {"Snapshot"}
        self.assertEqual(self.m.win_processes(), {})

    def test_the_command_line(self):
        text = "x.exe -c \u015f".encode("utf-16-le")
        full = {"peb": 0x1000, 0x1020: struct.pack("<Q", 0x2000), 0x2070: struct.pack("<HHIQ", len(text), len(text) + 2, 0, 0x3000), 0x3000: text + b"\0\0"}
        self.api.memory = dict(full)
        self.assertEqual(self.m.win_command_line(7), "x.exe -c \u015f")
        self.api.memory[0x3000] = b"\x00\xd8" * (len(text) // 2)
        self.assertEqual(self.m.win_command_line(7), "\ufffd" * (len(text) // 2), "half a letter is no reason to give up")
        self.api.memory = dict(full)
        self.assertEqual(self.m.win_command_line(8), "", "no access")
        self.api.fail = {"NtQuery"}
        self.assertEqual(self.m.win_command_line(7), "")
        self.api.fail, self.api.short = set(), True
        self.assertEqual(self.m.win_command_line(7), "", "a part of it is not an answer")
        self.api.short = False
        for change in ({"peb": None}, {0x1020: b""}, {0x2070: b"\0" * 16}, {0x2070: struct.pack("<HHIQ", 4, 6, 0, 0)}):
            self.api.memory = {**full, **change}
            self.assertEqual(self.m.win_command_line(7), "", change)
        self.api.memory = full
        with mock.patch.object(ctypes, "sizeof", lambda x: 4):
            self.assertEqual(self.m.win_command_line(7), "", "the offsets are those of a 64-bit process")

    def test_without_functions_of_a_layer_it_asks_windows_itself(self):
        me, line = os.getpid(), 'cmd.exe /c "some-tool.cmd"'.encode("utf-16-le")
        for pid, born in ((me, 50), (9, 30), (7, 40)):
            self.api.sids[pid], self.api.code[pid], self.api.born[pid] = ME, 259, born
        self.api.memory = {"peb": 0x1000, 0x1020: struct.pack("<Q", 0x2000), 0x2070: struct.pack("<HHIQ", len(line), len(line), 0, 0x3000), 0x3000: line}
        self.api.table = [(me, 7, "python.exe"), (7, 9, "cmd.exe"), (9, 4, "pwsh.exe")]
        with mock.patch.object(sys, "base_prefix", sys.prefix):
            self.assertEqual(self.m.claude_pid(wrapper=self.m.cmd_wrapper("some-tool")), 9)
        self.assertEqual(self.m.claude_pid(chain="9"), 9)
        self.assertEqual(self.m.claude_pid(chain="9 7"), 7, "the same command line: a fork of the same shell")
        self.api.table[2] = (9, 4, "claude.exe")
        self.assertEqual((self.m.claude_pid(), self.m.claude_pid(7), self.m.win_claude(self.m.win_processes(), 7)), (9, 9, 9))
        self.assertEqual(self.m.win_shell(self.m.win_processes(), me, self.m.cmd_wrapper("some-tool")), 9)
        self.assertEqual(self.m.win_parent(self.m.win_processes(), 7), 9)

    @staticmethod
    def row(local, remote, pid, a="127.0.0.1", b="127.0.0.1", state=5):
        def end(ip, port):
            return socket.inet_aton(ip) + struct.pack(">H", port) + b"\xff\xff"   # the upper half of a port field is undefined
        return struct.pack("<I", state) + end(a, local) + end(b, remote) + struct.pack("<I", pid)

    def test_the_peer_is_the_owner_of_the_clients_end(self):
        peer = Writer(("127.0.0.1", 50001), ("127.0.0.1", 47000))
        self.api.sids[9] = ME
        self.api.rows = [self.row(47000, 50001, 9), self.row(50001, 47000, 9, b="127.0.0.2"), self.row(50001, 47000, 9, a="127.0.0.2"),
                         self.row(50001, 47000, 7)]
        self.assertEqual(self.m.peer_pid(peer), 7)
        for other in (OTHER, None):
            self.assertEqual(self.m.peer_pid(peer, process_sid=lambda pid: other), 0, other)
        self.api.sids[7] = OTHER
        self.assertEqual(self.m.peer_pid(peer), 0, "a process of another user")
        self.api.sids[7], self.api.fail = ME, {"OpenProcess"}
        self.assertEqual(self.m.peer_pid(peer), 0, "a process that cannot be asked")
        self.api.fail, self.m._SID[:] = {"GetTokenInformation"}, []
        self.assertEqual(self.m.peer_pid(peer), 0, "this user cannot be told")
        self.api.fail = set()
        for ports in ((50002, 47000), (50001, 47001)):
            self.assertEqual(self.m.win_peer_pid(*ports), 0, ports)
        self.assertEqual(self.m.peer_pid(Writer(None, ("127.0.0.1", 47000))), 0)

    def test_the_listener_is_the_owner_of_the_listening_row(self):
        self.api.sids[9] = ME
        self.api.rows = [self.row(47000, 50001, 9), self.row(47000, 0, 9, a="0.0.0.0", b="0.0.0.0", state=2), self.row(47001, 0, 9, b="0.0.0.0", state=2),
                         self.row(47000, 4242, 7, b="0.0.0.0", state=2)]   # the remote port of a listening row has no meaning
        self.assertEqual((self.m.listener_pid(47000), self.m.listener_pid(47002)), (7, 0))
        self.assertEqual(self.m.win_peer_pid(47000, 4242), 0, "a listener is no peer")
        self.assertEqual(self.m.listener_pid(47000, process_sid=lambda pid: OTHER), 0, "a process of another user")

    def test_the_table_of_connections_may_grow_while_it_is_read(self):
        self.api.rows = [self.row(50001, 47000, 7)]
        for grow, pid in ((3, 7), (4, 7), (5, 0)):
            self.api.grow = grow
            self.assertEqual(self.m.win_peer_pid(50001, 47000), pid, grow)
            self.api.grow = 0
        self.api.tcp_error = 50
        self.assertEqual(self.m.win_peer_pid(50001, 47000), 0)


class Walk(unittest.TestCase):
    """win_claude_pid over given process tables."""

    def setUp(self):
        self.me = os.getpid()
        self.began = {self.me: "50", 101: "40", 102: "30", 103: "20", 104: "10"}
        self.lines = {}

    def walk(self, table, venv=False, chain="", of=None, wrapper=lp.cmd_wrapper("some-tool")):
        with mock.patch.object(lp.sys, "base_prefix", "base" if venv else sys.prefix), \
                mock.patch.object(lp.sys, "executable", os.path.join("v", "python.exe")):
            return lp.claude_pid(of, chain, wrapper, windows=True, processes=lambda: table, began=lambda p: self.began.get(int(p)),
                                 command_line=lambda p: self.lines.get(p, ""))

    def test_the_nearest_claude_and_a_reused_parent_pid(self):
        table = {self.me: (101, "python.exe"), 101: (102, "bash.exe"), 102: (103, "Claude.exe"), 103: (4, "explorer.exe")}
        self.assertEqual([self.walk(table), self.walk(table, of=101), self.walk(table, of=102)], [102, 102, 102])
        self.assertIsNone(self.walk(table, of=103), "an asked-for process is or has a claude, or it is nothing")
        self.assertIsNone(self.walk(table, of=999))
        self.began[101] = "60"
        self.assertEqual(self.walk(table), os.getppid())
        self.began[101] = "50"
        self.assertEqual(self.walk(table), 102, "started in the same tick")
        for gone in (self.me, 101):
            saved = self.began.pop(gone)
            self.assertEqual(self.walk(table), os.getppid(), gone)
            self.began[gone] = saved

    def test_the_walk_ends(self):
        self.began = {p: "1" for p in range(200, 260)}
        table = {p: (p + 1, "a.exe") for p in range(200, 250)}
        table[250] = (4, "claude.exe")
        self.assertEqual((self.walk(table, of=211), self.walk(table, of=210)), (250, None), "40 processes, the asked one included")
        self.assertIsNone(self.walk({200: (200, "a.exe")}, of=200), "its own parent")
        self.assertIsNone(self.walk({200: (0, "a.exe")}, of=200))
        for table in ({200: (200, "a.exe")}, {200: (0, "a.exe")}, {}):
            self.assertIsNone(lp.win_parent(table, 200, lambda p: "1"), table)

    def test_the_shell_is_the_window_not_the_cmd_of_one_call(self):
        table = {self.me: (101, "python.exe"), 101: (102, "cmd.exe"), 102: (103, "pwsh.exe"), 103: (4, "explorer.exe")}
        for line in (r'C:\WINDOWS\system32\cmd.exe /c ""C:\U x\bin\some-tool.cmd" open https://a/"',
                     r'C:\WINDOWS\system32\cmd.exe  /S /D /c" some-tool open https://a/ "'):
            self.lines[101] = line
            self.assertEqual(self.walk(table), 102, line)
        self.assertEqual(self.walk(table, wrapper=None), 101, "no entry point named: no cmd.exe is passed over")
        self.assertEqual(self.walk({**table, 101: (102, "sh.exe")}), 101, "only a cmd.exe is such a wrapper")
        self.assertEqual(self.walk({**table, 101: (999, "cmd.exe")}), 101, "its parent is gone: the wrapper is all there is")
        for line in ("cmd.exe", r'cmd /c "C:\job\night.bat"', r'cmd /c "D:\some-tool\night.bat"', r'cmd /c "some-tool-2.cmd"', r'cmd /k "some-tool.cmd"',
                     r'cmd /c "other-some-tool.cmd"'):
            self.lines[101] = line
            self.assertEqual(self.walk(table), 101, line)

    def test_the_launcher_of_a_venv_is_passed_over(self):
        table = {self.me: (101, "python.exe"), 101: (102, "Python.exe"), 102: (103, "cmd.exe"), 103: (104, "powershell.exe"), 104: (4, "explorer.exe")}
        self.lines[102] = 'cmd.exe /c "some-tool.cmd"'
        self.assertEqual(self.walk(table, venv=True), 103)
        self.assertEqual(self.walk(table), 101, "not a venv: a script that started the tool is its caller")
        self.assertEqual(self.walk({**table, 101: (102, "pwsh.exe")}, venv=True), 101, "only the launcher")
        self.assertEqual(self.walk({**table, 101: (999, "python.exe")}, venv=True), 101)
        for venv in (True, False):
            self.assertEqual(self.walk({self.me: (101, "python.exe")}, venv=venv), 101, "it runs, and it started after the table was read")

    def test_the_chain_of_a_git_bash_entry_point(self):
        table = {self.me: (101, "python.exe"), 101: (999, "sh.exe"), 102: (103, "bash.exe"), 103: (104, "claude.exe"), 104: (4, "explorer.exe")}
        self.assertEqual(self.walk(table, chain="102"), 103)
        self.assertIsNone(self.walk(table, chain="102", of=101), "the chain belongs to this process")
        table[103] = (104, "mintty.exe")
        self.assertEqual(self.walk(table, chain="102 103"), 102)
        self.lines = {102: "bash.exe -i", 103: "bash.exe -i", 104: "bash.exe -i"}
        self.assertEqual(self.walk(table, chain="102 103 104"), 104, "$(... | tail -1): two forks of the window's shell")
        self.lines[103] = "bash.exe script.sh"
        self.assertEqual(self.walk(table, chain="102 103 104"), 102, "a script is a shell of its own")
        self.lines = {}
        self.assertEqual(self.walk(table, chain="102 103"), 102, "two lines that cannot be read are not the same line")
        self.assertEqual([self.walk(table, chain=c) for c in ("777 102", "x 102", "-102")], [101] * 3, "nothing behind a broken link is used")
        table[105], self.began[105] = (4, "claude.exe"), "10"
        self.assertEqual([self.walk(table, chain=" ".join(["102"] * n + ["105"])) for n in (39, 40)], [105, 102], "40 links")
        self.began[102] = "50"
        self.assertEqual(self.walk(table, chain="102"), 102, "started in the same tick")
        self.began[102] = "60"
        self.assertEqual(self.walk(table, chain="102 103"), 101, "a reused pid")
        self.began[102] = "30"
        del self.began[self.me]
        self.assertEqual(self.walk(table, chain="102"), os.getppid(), "when this process started is not known: nothing is ours to trust")


class Given(unittest.TestCase):
    """The functions of a layer are what runs."""

    def test_each_question_goes_to_the_function_that_was_passed(self):
        asked = []

        def note(answer):
            return lambda *a: (asked.append(a), answer)[1]
        self.assertEqual(lp.pid_start(5, windows=True, began=note("9")), "9")
        with mock.patch.object(lp, "win_peer_pid", note(4)), mock.patch.object(lp, "win_only_me", note(None)):
            self.assertEqual(lp.peer_pid(Writer(("127.0.0.1", 1), ("127.0.0.1", 2)), windows=True, process_sid=ME), 4)
            self.assertEqual(lp.peer_pid(Writer(("127.0.0.2", 1), ("127.0.0.1", 2)), windows=True, process_sid=ME), 0)
            lp.only_me("p", True, windows=True)
        self.assertEqual(asked, [(5,), (1, 2, ME), ("p", True)])

    def test_the_pattern_takes_the_name_as_text(self):
        self.assertTrue(lp.cmd_wrapper("a.b").search('cmd /c "A.B.cmd" x'))
        self.assertIsNone(lp.cmd_wrapper("a.b").search('cmd /c "aXb.cmd" x'))
        self.assertIsInstance(lp.cmd_wrapper("x"), re.Pattern)


if __name__ == "__main__":
    unittest.main()
