"""Shares text files with a team through a git repository, from a clone that only the sharing job uses, and counts a person's own commits in the
clones of a machine.

One attempt: prepare() sets the clone to the remote branch, the side writes its files, publish() commits and pushes them. A push that is refused
because somebody else was faster needs no merge: retry() runs the whole attempt again on the fresh state.

Git(...) runs git in two ways. run() is for the job's own clone: no hooks, but the credential helpers stay on for the push. read() is for clones
somebody else owns: none of their settings can start a program, and git takes no lock there. Both have a time limit, never ask for a password,
work on the clone they are given whatever repo the environment names (OTHER_REPO), and report a failure to `failed(name, code, output)`: name is the
program and its first argument only, because a remote URL can hold a password.

Values a side passes: the environment (a function; quiet_environment() is the usual one) and `failed`, the branch and the time limits, every path
and remote, the message of a commit and the name and address it gets on a machine without a git identity, and the files that are no work (noise()).
"""
import os
import random
import re
import subprocess
import time

from kit_core import hidden

# A clone's own config must not run code: -c on the command line beats .git/config (file monitor, hooks, ssh, pager, external diff, credential
# helpers, ext:: transport).
SAFE = ("-c", "core.fsmonitor=false", "-c", "core.hooksPath=" + os.devnull, "-c", "core.sshCommand=ssh", "-c", "core.pager=cat",
        "-c", "core.editor=true", "-c", "diff.external=", "-c", "credential.helper=", "-c", "protocol.ext.allow=never",
        "-c", "protocol.file.allow=user", "-c", "gc.auto=0", "-c", "maintenance.auto=false", "-c", "fetch.fsckObjects=false")
OWN = ("-c", "core.hooksPath=" + os.devnull, "-c", "core.fsmonitor=false", "-c", "gc.auto=0")
PORTS = {"https": "443", "http": "80", "ssh": "22", "git": "9418"}   # the ones an address need not name
NO_FAILURE = (("config",), ("rev-parse",), ("diff",))   # exit code 1 of these is an answer: key not set, no such commit, there is a difference
# What git itself calls local to one repo (git rev-parse --local-env-vars) and the namespace: set by a hook or a script around the job, they beat -C.
# GIT_CONFIG_PARAMETERS and GIT_CONFIG_COUNT stay: they hold settings such as the sign-in and name no repo.
OTHER_REPO = {"GIT_DIR", "GIT_WORK_TREE", "GIT_IMPLICIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
              "GIT_NAMESPACE", "GIT_PREFIX", "GIT_CONFIG", "GIT_GRAFT_FILE", "GIT_SHALLOW_FILE", "GIT_NO_REPLACE_OBJECTS", "GIT_REPLACE_REF_BASE"}
REFS = ("origin/dev", "origin/main", "origin/master")   # where finished work is: the first one a clone has
SKIPPED_FOLDERS = {"node_modules", "bin", "obj", "venv", "__pycache__"}


def quiet_environment():
    """This process's environment, in which git and gh ask nothing and answer in English."""
    return {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never", "LC_ALL": "C"}


def _repo(address):
    """What is the same in all addresses of one repo: no protocol, usual port of it, sign-in, capitals, ".git" or last slash; of a local
    one the real path."""
    address = re.sub(r"(\.git)?/*$", "", address.strip().replace("\\", "/"))
    m = re.match(r"(?:(\w[\w+.-]+)://(?:[^@/]*@)?([^/:]+)(?::(\d+))?/|(?:[^@/]*@)?([^/:]{2,}):)(.*)", address)   # {2,}: C:/x is a local path
    if m and not address.startswith("file:"):
        port = "" if m[3] in (None, PORTS.get((m[1] or "").lower())) else ":" + m[3]
        return ((m[2] or m[4]) + port + "/" + m[5].strip("/")).lower()
    return os.path.normcase(os.path.realpath(re.sub(r"^file://(?:/(?=[A-Za-z]:))?", "", address)))


def _short(text):
    return text.replace("\n", " ")[:200]


# ---- the shared files

def read_text(path):
    """The text of a file, or None when it is missing or unreadable."""
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except (OSError, ValueError):
        return None


def read_existing(path, refusal, read=read_text):
    """The text of a file that is written again with an addition, "" when there is none yet. RuntimeError(refusal) when it is there but cannot be
    read: written again it would lose what it holds."""
    text = read(path)
    if text is None and os.path.exists(path):
        raise RuntimeError(refusal)
    return text or ""


def write_text(path, text):
    """Write a file of the clone, its folder too; line ends are the same on every system."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


# ---- what a commit changed

def noise(*names):
    """Pattern for paths that are no work of a person: lock files, generated and minified files, data, build and vendor folders, and every file
    whose name begins with one of `names`."""
    more = "|(%s)[^/]*" % "|".join(map(re.escape, names)) if names else ""
    return re.compile(
        r"(^|/)(package-lock\.json|yarn\.lock|pnpm-lock\.yaml|packages\.lock\.json|[^/]*\.lock"
        r"|[^/]*\.min\.js|[^/]*\.min\.css|[^/]*\.map|[^/]*ModelSnapshot\.cs|Migrations/[^/]*\.Designer\.cs"
        r"|[^/]*\.(pdf|cdr|bad|jsonl|svg)|[^/]*\.g\.(i\.)?cs" + more + r")$"   # cdr: call records; bad: rows a bulk load refused; jsonl: machine logs
        r"|(^|/)(bin|obj|node_modules|dist|build)/|(^|/)wwwroot/lib/")


def numstat_path(path):
    """New path of a numstat path field (`a => b`, `dir/{a => b}/f`)."""
    if " => " not in path:
        return path
    if "{" in path:
        path = re.sub(r"\{([^{}]*) => ([^{}]*)\}", r"\2", path)
        return path.replace("//", "/")
    return path.split(" => ", 1)[1]


def numstat(text, noise_pattern):
    """{hash: (added, deleted)} from `git log --format=%x01%H --numstat -M`. Binary files (`-`), noise and pure renames (0/0) add nothing; a
    commit that only had such files still appears with (0, 0)."""
    result, commit = {}, None
    for line in (text or "").split("\n"):
        if line.startswith("\x01"):
            commit = line[1:].strip()
            if commit:
                result.setdefault(commit, (0, 0))
            continue
        part = line.split("\t", 2)
        if commit is None or len(part) != 3 or not (part[0].isdigit() and part[1].isdigit()):
            continue
        added, deleted = int(part[0]), int(part[1])
        if (added == 0 and deleted == 0) or noise_pattern.search(numstat_path(part[2])):
            continue
        a, d = result[commit]
        result[commit] = (a + added, d + deleted)
    return result


def clones(root, depth=2):
    """Git clones and worktrees under the root (the root's children, and theirs); a clone is not descended into."""
    found = []

    def walk(folder, level):
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            return
        for name in names:
            if name.startswith(".") or name in SKIPPED_FOLDERS:
                continue
            path = os.path.join(folder, name)
            if os.path.exists(os.path.join(path, ".git")):
                found.append(path)
            elif level < depth and os.path.isdir(path):
                walk(path, level + 1)
    if os.path.exists(os.path.join(root, ".git")):
        found.append(root)
    else:
        walk(root, 1)
    return found


# ---- git

def retry(attempt, tries, hopeless=lambda error: False):
    """(result, None) of the first attempt() without a RuntimeError, else (None, text of the last error). Between two attempts it waits 1 to 4
    seconds, so two machines do not meet again; an error that is hopeless(text) ends it at once."""
    error = None
    for i in range(tries):
        try:
            return attempt(), None
        except RuntimeError as e:
            error = str(e)
            if hopeless(error):
                break
            if i < tries - 1:
                time.sleep(1 + random.random() * 3)
    return None, error


class Git:
    def __init__(self, environment, failed, branch="main", timeout=120, clone_timeout=300):
        self.environment, self.failed, self.branch, self.timeout, self.clone_timeout = environment, failed, branch, timeout, clone_timeout

    def _start(self, name, args, timeout):
        """(finished process, ""), or (None, kind of error) when git did not start or was not done in time; that is reported here."""
        env = {k: v for k, v in self.environment().items() if k.upper() not in OTHER_REPO}
        try:
            return hidden.run(["git", *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                              env=env, stdin=subprocess.DEVNULL), ""
        except (subprocess.TimeoutExpired, OSError) as e:
            self.failed(name, type(e).__name__, "")
            return None, type(e).__name__

    def read(self, folder, *args, timeout=30):
        """The output of a git command that only reads, in a clone of somebody else; None on any failure."""
        name = "git " + (args[0] if args else "")
        r, _ = self._start(name, ["--no-optional-locks", *SAFE, "-C", str(folder), *args], timeout)
        if r is None:
            return None
        if r.returncode != 0:
            if not (r.returncode == 1 and args[:1] in NO_FAILURE):
                self.failed(name, r.returncode, r.stderr)
            return None
        return r.stdout.strip()

    def run(self, clone, *args, timeout=None):
        """(exit code, output) of a git command in the job's own clone; (1, kind of error) when it did not run or was not done in time."""
        name = "git " + (args[0] if args else "")
        r, error = self._start(name, [*OWN, "-C", str(clone), *args], self.timeout if timeout is None else timeout)
        if r is None:
            return 1, error
        if r.returncode != 0 and not (r.returncode == 1 and args[:1] in NO_FAILURE):
            self.failed(name, r.returncode, r.stdout + r.stderr)
        return r.returncode, (r.stdout + r.stderr).strip()

    def prepare(self, clone, remote):
        """The job's clone, made when it is missing and set to the remote branch. What was changed in it is gone, also what a run that was stopped
        between writing and committing left there. A folder that is the clone of another repo is left as it is. RuntimeError."""
        branch, origin = self.branch, "origin/" + self.branch
        if not os.path.isdir(os.path.join(clone, ".git")):
            os.makedirs(os.path.dirname(clone), exist_ok=True)
            r, error = self._start("git clone", ["clone", "--quiet", "--branch", branch, remote, clone], self.clone_timeout)
            if r is None:
                raise RuntimeError("clone: " + error)
            if r.returncode != 0:
                self.failed("git clone", r.returncode, r.stderr or r.stdout)
                raise RuntimeError("clone: " + _short((r.stderr or r.stdout).strip()))
        address = self.read(clone, "config", "--get", "remote.origin.url")   # without what git writes beside its answer (GIT_TRACE, a warning)
        if address is None or _repo(address) != _repo(remote):   # the addresses are not named: one can hold a password
            raise RuntimeError("clone: %s is not a clone of the repo to share with (its origin is another one or cannot be read); nothing in it was changed. "
                               "Move it away or correct the address of the repo." % clone)
        self._free_index(clone)
        for args in (("fetch", "--quiet", "origin", branch), ("checkout", "--quiet", "--force", "-B", branch, origin),
                     ("reset", "--quiet", "--hard", origin), ("clean", "-fdq")):
            rc, out = self.run(clone, *args)
            if rc != 0:
                raise RuntimeError("git %s: %s" % (args[0], _short(out)))

    def _free_index(self, clone):
        """Delete the index.lock that a git killed in the middle left: only the job works in this clone, and no git call of it lasts as long as that
        file is old. A younger one stays, git then says what is wrong."""
        lock = os.path.join(clone, ".git", "index.lock")
        try:
            if time.time() - os.path.getmtime(lock) > max(self.timeout, self.clone_timeout):
                os.remove(lock)
        except OSError:
            pass   # there is none, or it cannot be deleted

    def publish(self, clone, folder, message, name, address):
        """Commit what changed in `folder` of the clone and push it: True, or False when nothing changed there. Without a git identity on this
        machine the commit is by `name` <`address`>. RuntimeError."""
        self.run(clone, "add", "--", folder)
        if self.run(clone, "diff", "--cached", "--quiet")[0] == 0:
            return False
        commit = ("commit", "--quiet", "-m", message)
        rc, out = self.run(clone, *commit)
        if rc != 0 and "identity" in out.lower():
            rc, out = self.run(clone, "-c", "user.name=" + name, "-c", "user.email=" + address, *commit)
        if rc != 0:
            raise RuntimeError("commit: " + _short(out))
        self.push(clone)
        return True

    def push(self, clone, only_try=False):
        """Push the clone to the remote branch, never by force. only_try: this machine must sign in at the remote, but nothing is written. RuntimeError."""
        rc, out = self.run(clone, "push", *(["--dry-run"] if only_try else []), "--quiet", "origin", "HEAD:" + self.branch)
        if rc != 0:
            raise RuntimeError("push: " + _short(out))

    def own_commits(self, address, root, noise_pattern, hours=24):
        """(commits, added lines, deleted lines) by the author `address` in the last `hours` hours on the integration branch (REFS) of any clone
        under `root`; the same commit in two clones counts once. None when unknown."""
        if not address or not root:
            return None
        total = {}
        for clone in clones(root):
            for ref in REFS:
                if self.read(clone, "rev-parse", "--verify", "-q", ref + "^{commit}") is not None:
                    total.update(numstat(self.read(clone, "-c", "core.quotepath=false", "log", ref, "--no-merges", "--numstat", "-M",
                                                   "--since=%d hours ago" % hours, "-F", "-i", "--author=" + address, "--format=%x01%H",
                                                   timeout=120), noise_pattern))
                    break
        return len(total), sum(a for a, _ in total.values()), sum(d for _, d in total.values())
