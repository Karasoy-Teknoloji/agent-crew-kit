#!/usr/bin/env python3
"""One core, two sides: take a core module, see a changed copy, give a fix back, and keep private data out of the core.

  python3 core_sync.py status [--pins REF]             is every copy in this repo what the core has at its pin; --pins (for CI, with a fresh
                                                       core clone): and is every pin a commit of REF with exactly these files
  python3 core_sync.py take MODULE[@VERSION] ... [--ref REF]    copy a module (and what it needs) from the core clone; an older version = rollback
  python3 core_sync.py update [--ref REF]              take every pinned module that has a newer version on REF (default origin/main)
  python3 core_sync.py gate                            may this commit enter a side: exit 3 when it changes a copy in place
  python3 core_sync.py offer MODULE                    merge this repo's changed copy into the core clone's working tree
  python3 core_sync.py guard --commit-msg FILE | --range A..B | --pre-push REMOTE    may this commit enter the core
  python3 core_sync.py install-hook                    make git run the guard in this core clone (commit-msg, pre-push)

  --repo DIR   the repo to work on (default: the one this file is in)
  --core DIR   the core clone (default: env KIT_CORE_REPO, else the first line of ~/.config/claude-shared/core-repo)

A module is a set of files under tools/kit_core/, at the same path in the core and on both sides; tools/kit_core/manifest.json (core only)
lists its version, files and the modules it needs. A side records what it took in tools/kit_core.lock.json: version, core commit and a hash per
file, and by hand `layers`, the side's own files over the module. Nothing here commits, pushes or fetches.
A rollback (`take` of an older version) records the version it left as `skip`: `update` does not bring that one back, only a newer one.
`gate` is for a side's pre-commit hook: it compares the staged copies with the staged lock file, without the core and without a network.

The guard reads the added lines, file paths, messages and author addresses of a commit. It refuses home paths, issue references, chat ids,
vault paths, private addresses, internal hosts, e-mail addresses, text that is not UTF-8 and every word of the private word lists; before a
push also in the names of branches and tags and in the text of a tag. In tools/kit_core it refuses a change without a higher version, a file no module lists, an import from outside the standard library and the core, and a top-level import that
fails on Windows (put it in a function or a `try`). The word lists are never in the core: --words FILE, env KIT_CORE_WORDS (paths, os.pathsep between them), ~/.config/claude-shared/core-words (a path per line)
and <repo>/tools/kit_core.words. No list, or one that cannot be read, refuses the commit. A line of a list is a word or phrase, `word*`
matches its beginnings, `#` starts a comment; case and Turkish letters do not matter. A refusal names the rule and the place, never
the word. It does not look for passwords and tokens: a secret scanner does that.

Exit codes: 0 fine, 1 changed copy / refused commit / merge conflict, 2 error, 3 refused by `gate` (a code no crash has). Stdlib only.
"""
import argparse
import ast
import hashlib
import json
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(__file__))))  # python -I drops the script dir
from kit_core import hidden  # noqa: E402
from kit_core.text import fold  # noqa: E402
from kit_core.upstream_check import LOCK, GitError, git, utf8_output  # noqa: E402

HERE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
CORE_DIR = "tools/kit_core/"
MANIFEST = CORE_DIR + "manifest.json"
CONFIG = os.path.join(os.path.expanduser("~"), ".config", "claude-shared")
ZERO = re.compile(r"^0+$")
# every setting of the user's git that would change or hide a line of a diff is overruled
DIFF = ("-U0", "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames", "--no-relative", "--submodule=short", "--src-prefix=a/", "--dst-prefix=b/")


class SyncError(Exception):
    pass


def read(path):
    """A text file with LF line ends (a Windows checkout may hold CRLF); None when it does not exist."""
    try:
        with open(path, encoding="utf-8", newline="") as f:
            return f.read().replace("\r\n", "\n")
    except FileNotFoundError:
        return None


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def at(repo, ref, path):
    """The text of a file in a commit (`ref`) or in the index (`ref` ""); None when it is not there."""
    try:
        return git(repo, "show", "%s:%s" % (ref, path), errors="strict")
    except GitError:
        return None


def number(version):
    try:
        return tuple(int(x) for x in str(version).split("."))
    except ValueError:
        raise SyncError("not a version number: %s" % version)


def inside(paths):
    """The paths, all of them files in tools/kit_core/: a manifest or a lock never makes this tool write or delete elsewhere."""
    for p in paths:
        if not p.startswith(CORE_DIR) or re.search(r"[\\:]", p) or {"", ".", ".."} & set(p.split("/")):
            raise SyncError("not a file in %s: %s" % (CORE_DIR, p))
    return paths


def manifest(repo, ref):
    text = at(repo, ref, MANIFEST)
    modules = json.loads(text)["modules"] if text else {}
    for m in modules.values():
        inside([CORE_DIR + f for f in m["files"]])
    return modules


def load_lock(repo):
    text = read(os.path.join(repo, LOCK))
    lock = json.loads(text) if text else {"modules": {}}
    for m in lock["modules"].values():
        inside(m["files"])
    return lock


def list_lines(text):
    """The lines of a hand-written list; an editor's byte order mark is not part of the first one."""
    return [x.strip() for x in text.lstrip("\ufeff").splitlines() if x.strip()]


def config_lines(name):
    return list_lines(read(os.path.join(CONFIG, name)) or "")


def core_clone(arg):
    path = arg or os.environ.get("KIT_CORE_REPO") or (config_lines("core-repo") or [""])[0]
    return os.path.expanduser(path) if path else None


# ---------------------------------------------------------------- the copies of a side

def changed_files(repo, module):
    """[(path, "changed" | "missing")] of the copies of one pinned module that differ from their pin."""
    out = []
    for path, want in module["files"].items():
        text = read(os.path.join(repo, path))
        if text is None or digest(text) != want:
            out.append((path, "missing" if text is None else "changed"))
    return out


def unlisted(repo, lock):
    """Files in tools/kit_core/ that no pinned module brought: the folder holds copies only."""
    known, found = {f for m in lock["modules"].values() for f in m["files"]}, []
    base = os.path.join(repo, CORE_DIR)
    for d, dirs, files in os.walk(base):
        dirs[:] = [x for x in dirs if x != "__pycache__"]
        found += [os.path.relpath(os.path.join(d, f), repo).replace(os.sep, "/") for f in files]
    return sorted(set(found) - known)


def false_pins(repo, core, ref):
    """What the lock says that the core does not: a pinned commit outside `ref`, or a hash that is not the one of the file in that commit."""
    out = []
    for name, m in sorted(load_lock(repo)["modules"].items()):
        try:
            git(core, "merge-base", "--is-ancestor", m["commit"], ref)
        except GitError:
            out.append("%s %s: its commit %s is not in %s of the core" % (name, m["version"], m["commit"][:9], ref))
            continue
        for path, want in m["files"].items():
            text = at(core, m["commit"], path)
            if text is None or digest(text) != want:
                out.append("%s %s: %s is not what the core has in that commit" % (name, m["version"], path))
    return out


def status(repo, core=None, ref="HEAD", pins=None, out=print):
    lock, drift = load_lock(repo), False
    if pins:
        if not core:
            raise SyncError("--pins needs a core clone")
        for line in false_pins(repo, core, pins):
            drift = True
            out("false pin: " + line)
    if not lock["modules"]:
        out("no core module is pinned here (%s)" % LOCK)
    newest = manifest(core, ref) if core else {}
    for name, m in sorted(lock["modules"].items()):
        bad = changed_files(repo, m)
        there = newest.get(name, {}).get("version")
        behind = there and number(there) > number(m["version"])
        out("%s %s: %s%s" % (name, m["version"], "changed here" if bad else "same as the core", "; the core has %s" % there if behind else ""))
        for path, what in bad:
            out("  %s %s" % (what, path))
        if bad:
            drift = True
            out("  keep the change:  core_sync.py offer %s   then commit it in the core clone and take it on both sides" % name)
            out("  drop the change:  core_sync.py take %s@%s --force" % (name, m["version"]))
        elif behind:
            out("  update:  core_sync.py take %s" % name)
        for path in m.get("layers", []):
            if not os.path.isfile(os.path.join(repo, path)):
                drift = True
                out("  layer not found: %s   (renamed? correct `layers` in %s)" % (path, LOCK))
    for path in unlisted(repo, lock):
        drift = True
        out("not from the core: %s   (a side's own code belongs outside %s)" % (path, CORE_DIR))
    return 1 if drift else 0


def commit_of(core, ref, name, version):
    """The newest commit of `ref` whose manifest has `name` at `version`."""
    for sha in git(core, "log", "--format=%H", ref, "--", MANIFEST).split():
        if manifest(core, sha).get(name, {}).get("version") == version:
            return sha
    raise SyncError("the core has no %s@%s" % (name, version))


def take(repo, core, specs, ref="HEAD", force=False, out=print):
    lock, plan = load_lock(repo), {}

    def add(name, sha, asked):
        m = manifest(core, sha).get(name)
        if not m:
            raise SyncError("the core has no module %s at %s" % (name, sha[:9]))
        have = lock["modules"].get(name)
        if not asked and (name in plan or have and number(have["version"]) >= number(m["version"])):
            return   # a needed module is never rolled back along the way
        if not asked and have and number(m["version"]) <= number(have.get("skip", "0")):
            raise SyncError("needs %s %s, which was rolled back here: take it by name, or wait for a newer one" % (name, m["version"]))
        plan[name] = (sha, m)
        for need in m.get("needs", []):
            add(need, sha, False)
    for spec in specs:
        name, _, version = spec.partition("@")
        add(name, commit_of(core, ref, name, version) if version else git(core, "rev-parse", ref + "^{commit}").strip(), True)
    new, pinned = {}, {p: (name, want) for name, m in lock["modules"].items() for p, want in m["files"].items()}
    for name, (sha, m) in plan.items():
        for path in (CORE_DIR + f for f in m["files"]):
            text = at(core, sha, path)
            if text is None:
                raise SyncError("the core lacks %s at %s" % (path, sha[:9]))
            other = new[path][0] if path in new else pinned.get(path, (name,))[0]
            if other != name and (path in new or other not in plan):
                raise SyncError("%s belongs to %s and to %s: take both, at versions that agree" % (path, other, name))
            new[path] = (name, text)
    gone = [p for p, (name, _) in pinned.items() if name in plan and p not in new]
    if not force:   # a copy that already equals the new version (its own fix came back) loses nothing
        for path in [*new, *gone]:
            here = read(os.path.join(repo, path))
            if here is None or path in new and here == new[path][1]:
                continue
            if path not in pinned:
                raise SyncError("%s exists here and did not come from the core: move it away, or drop it with --force" % path)
            if digest(here) != pinned[path][1]:
                raise SyncError("%s was changed here (%s): offer it first, or drop the change with --force" % (pinned[path][0], path))
    for path in gone:
        if os.path.exists(os.path.join(repo, path)):
            os.remove(os.path.join(repo, path))
    for path, (_, text) in new.items():
        write(os.path.join(repo, path), text)
    for name, (sha, m) in sorted(plan.items()):
        texts, old = {p: t for p, (owner, t) in new.items() if owner == name}, lock["modules"].get(name, {})
        entry = {"version": m["version"], "commit": sha, "files": {p: digest(t) for p, t in sorted(texts.items())}}
        if old.get("layers"):
            entry["layers"] = old["layers"]
        left = [v for v in (old.get("version"), old.get("skip")) if v and number(v) > number(m["version"])]
        if left:
            entry["skip"] = max(left, key=number)
        lock["modules"][name] = entry
        out("%s %s -> %s (core %s)" % (name, old.get("version", "none"), m["version"], sha[:9]))
    lock["modules"] = dict(sorted(lock["modules"].items()))
    write(os.path.join(repo, LOCK), json.dumps(lock, indent=1, ensure_ascii=False) + "\n")
    return 0


def update(repo, core, ref="origin/main", out=print):
    """Takes what is newer on `ref`, one module after the other, so that one that cannot be taken holds up no other. 0 also when nothing is newer."""
    newest, failed, taken = manifest(core, ref), 0, 0
    if not newest:
        raise SyncError("the core has no manifest at %s" % ref)
    for name in sorted(load_lock(repo)["modules"]):
        m = load_lock(repo)["modules"][name]   # read again: an earlier take may have brought this one along
        if name not in newest or number(newest[name]["version"]) <= max(number(m["version"]), number(m.get("skip", "0"))):
            continue
        try:
            take(repo, core, [name], ref, out=out)
            taken += 1
        except SyncError as e:
            failed += 1
            out("%s %s stays: %s" % (name, m["version"], e))
    if not taken and not failed:
        out("nothing newer in the core")
    return 2 if failed else 0


def gate(repo, out=print):
    """Refuses a commit that leaves a copy different from its pin. Reads the index, so a `take` passes and a partly staged one does not."""
    try:
        touched = git(repo, "diff", "--cached", "--name-only", "--no-renames", "--", CORE_DIR, LOCK).split()
    except GitError:   # no commit yet
        touched = [LOCK]
    text = at(repo, "", LOCK)
    if not touched or not text:
        return 0
    pinned = {p: (name, want) for name, m in json.loads(text)["modules"].items() for p, want in m["files"].items()}
    bad = []
    for path in sorted(inside(pinned)):
        staged = at(repo, "", path)
        if staged is None or digest(staged) != pinned[path][1]:
            bad.append((path, pinned[path][0]))
    bad += [(p, None) for p in touched if p.startswith(CORE_DIR) and p not in pinned and at(repo, "", p) is not None]
    if not bad:
        return 0
    out("refused: files of the shared core are changed in the core, not in a copy of it.")
    for path, name in bad:
        out("  %s   %s" % (path, "(%s)" % name if name else "(no core module brought this file: a side's own code belongs outside %s)" % CORE_DIR))
    for name in sorted({n for _, n in bad if n}):
        out("  give the change to the core:  core_sync.py offer %s, commit it there, then  core_sync.py take %s  here" % (name, name))
    return 3


def merge3(ours, base, theirs):
    """(merged text, conflicts) of git's three-way merge."""
    with tempfile.TemporaryDirectory() as d:
        paths = []
        for name, text in (("side", ours), ("pin", base), ("core", theirs)):
            paths.append(os.path.join(d, name))
            write(paths[-1], text)
        r = hidden.run(["git", "merge-file", "-p", "-L", "side", "-L", "pin", "-L", "core", *paths], capture_output=True, timeout=60)
    if r.returncode < 0 or r.returncode > 127:
        raise SyncError("git merge-file: " + r.stderr.decode("utf-8", "replace").strip())
    return r.stdout.decode("utf-8").replace("\r\n", "\n"), r.returncode


def offer(repo, core, name, words, out=print):
    lock = load_lock(repo)
    if name not in lock["modules"]:
        raise SyncError("%s is not pinned here" % name)
    m = lock["modules"][name]
    todo = [p for p, what in changed_files(repo, m) if what == "changed"]
    if not todo:
        out("%s: no change to offer" % name)
        return 0
    if git(core, "status", "--porcelain", "--", *todo).strip():
        raise SyncError("the core clone has uncommitted work in these files; finish that first")
    result, conflicts, found = {}, 0, []
    for path in todo:
        ours, base, theirs = read(os.path.join(repo, path)), at(core, m["commit"], path), read(os.path.join(core, path))
        if base is None or theirs is None:
            raise SyncError("the core clone lacks %s (fetch it, or the pin is not from this core)" % path)
        result[path], n = merge3(ours, base, theirs)
        conflicts += n
        old = set(theirs.split("\n"))
        found += scan([(path, i, x) for i, x in enumerate(result[path].split("\n"), 1) if x not in old], words)
    if found:
        return refuse(found, out)   # nothing was written: private text does not even reach the core's working tree
    for path, text in result.items():
        write(os.path.join(core, path), text)
        out("wrote %s" % path)
    out("next, in the core clone: %sraise the version of %s in %s, run its tests, commit; then `take %s` on both sides"
        % ("solve %d conflict(s), " % conflicts if conflicts else "", name, MANIFEST, name))
    return 1 if conflicts else 0


# ---------------------------------------------------------------- the separation guard

PLACEHOLDER = r"(?!(?:user|username|name|you|me|someone|example|runner)(?![\w-]|\.\w))"
RULES = [(rule, re.compile(rx)) for rule, rx in (
    ("home-path", r"(?:/home/|/Users/|[A-Za-z]:[\\/]+Users[\\/]+)" + PLACEHOLDER + r"[\w.-]+"),
    ("issue-ref", r"[\w.-]+#\d+\b|(?:^|[\s(\[])#\d+\b"),
    ("chat-id", r"\b[UCWDGTB](?=[A-Z0-9]*\d)[A-Z0-9]{8,10}\b"),
    ("vault-path", r"\b(?:kv|secret)/[\w-]+/[\w-]+"),
    ("private-address", r"\b(?:10\.\d+|192\.168|172\.(?:1[6-9]|2\d|3[01])|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7]))\.\d+\.\d+\b"),
    ("internal-host", r"(?i)\b[\w-]+\.(?:local|lan|internal|ts\.net)(?![\w(-]|\.\w)"),
    ("e-mail", r"(?i)\b(?!noreply@|git@)[\w.+-]+@(?!(?:[\w-]+\.)*(?:example\.(?:com|org|net)|invalid|users\.noreply\.github\.com)\b)(?:[\w-]+\.)+[a-z]{2,}\b"),
)]
NOT_ON_WINDOWS = {"fcntl", "grp", "pty", "pwd", "resource", "syslog", "termios", "tty"}
NOREPLY = re.compile(r"(?i)^(?:noreply@github\.com|[^@\s]+@users\.noreply\.github\.com)$")


def word_rules(paths):
    """One pattern for all words of the private lists. A missing, unreadable or empty set of lists is an error: the guard cannot vouch then."""
    words = []
    for path in paths:
        text = read(os.path.expanduser(path))
        if text is None:
            raise SyncError("a private word list cannot be read; the guard refuses without it")
        words += [fold(x.split("#", 1)[0].strip()) for x in list_lines(text)]
    words = sorted({w for w in words if w}, key=len, reverse=True)
    if not words:
        raise SyncError("no private word list: --words, KIT_CORE_WORDS or ~/.config/claude-shared/core-words; the guard refuses without it")
    parts = [re.escape(w[:-1]) if w.endswith("*") else re.escape(w) + r"(?![^\W_])" for w in words]
    return re.compile(r"(?<![^\W_])(?:%s)" % "|".join(parts))


def word_lists(repo, args=()):
    own = os.path.join(repo, "tools", "kit_core.words")
    env = [x for x in (os.environ.get("KIT_CORE_WORDS") or "").split(os.pathsep) if x]
    return list(args or []) + env + config_lines("core-words") + ([own] if os.path.isfile(own) else [])


def scan(lines, words):
    """[(rule, place)] for (path or label, line number, text) entries."""
    found = []
    for where, n, text in lines:
        place = "%s:%d" % (where, n)
        found += [(rule, place) for rule, rx in RULES if rx.search(text)]
        if words.search(fold(text)):
            found.append(("private-word", place))
        if re.search("[\ud800-\udfff]", text):   # bytes git() could not decode: the rules above cannot read them either
            found.append(("not-utf-8", place))
    return found


def added(diff):
    """([(path, line, text)], [paths], [binary paths]) of a -U0 git diff: the lines it adds and the files it touches."""
    lines, paths, binary, path, n = [], [], [], None, 0
    in_hunk = False
    for x in diff.split("\n"):
        if x.startswith("diff --git "):
            in_hunk, path = False, x[len(x) // 2 + 6:]   # "a/<path> b/<path>": without renames both halves are the same path
            path = path[2:] if path.startswith("b/") else path
            paths.append(path)
        elif not in_hunk and x.startswith("Binary files "):
            binary.append(path)
        elif x.startswith("@@ "):
            in_hunk, n = True, int(re.match(r"@@ -\S+ \+(\d+)", x).group(1))
        elif in_hunk and x.startswith("+"):
            lines.append((path, n, x[1:]))
            n += 1
    return lines, paths, binary


def module_rules(repo, old, new, paths):
    """The rules of tools/kit_core for a change from commit `old` (None: no parent) to `new` ("" = the index)."""
    touched = [p for p in paths if p.startswith(CORE_DIR) and p != MANIFEST and at(repo, new, p) is not None]
    if not touched:
        return []
    before, after, found = manifest(repo, old) if old else {}, manifest(repo, new), []
    owner = {CORE_DIR + f: name for name, m in after.items() for f in m["files"]}
    for p in touched:
        name = owner.get(p)
        if not name:
            found.append(("unlisted-file", p))
            continue
        if name in before and number(after[name]["version"]) <= number(before[name]["version"]):
            found.append(("version-not-raised", "%s (%s)" % (p, name)))
        if p.endswith(".py") and "/tests/" not in p:
            found += [(rule, "%s:%d" % (p, line)) for rule, line in imports(at(repo, new, p))]
    return found


def imports(source):
    """[(rule, line)] of the imports a core module may not have."""
    try:
        tree = ast.parse(source)
    except SyntaxError as e:
        return [("syntax-error", e.lineno or 1)]
    out, top = [], set(tree.body)
    for n in ast.walk(tree):
        names = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module or ""] if isinstance(n, ast.ImportFrom) else []
        if any(x.split(".")[0] not in sys.stdlib_module_names and x.split(".")[0] != "kit_core" for x in names):
            out.append(("outside-import", n.lineno))
        elif n in top and any(x.split(".")[0] in NOT_ON_WINDOWS for x in names):
            out.append(("not-on-windows", n.lineno))
    return out


def check(repo, diff, message, emails, old, new, label, words):
    lines, paths, binary = added(diff)
    found = scan(lines, words)
    found += scan([("path of a file", i, p) for i, p in enumerate(paths, 1)], words)
    found += scan([("message", i, x) for i, x in enumerate(message.split("\n"), 1)], words)
    found += [("binary-file", p) for p in binary]
    found += [("odd-path", p) for p in paths if p.startswith('"')]   # git quotes a name with a quote, a backslash or a control character
    found += [("author-address", "author or committer") for e in emails if not NOREPLY.match(e)]
    if not any(rule == "not-utf-8" for rule, _ in found):
        found += module_rules(repo, old, new, paths)
    return [(rule, "%s%s" % (label, place)) for rule, place in dict.fromkeys(found)]


def check_staged(repo, message, words):
    diff = git(repo, "diff", "--cached", *DIFF, errors="surrogateescape")
    emails = {re.search(r"<([^>]*)>", git(repo, "var", v)).group(1) for v in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT")}
    try:
        old = git(repo, "rev-parse", "--verify", "-q", "HEAD").strip()
    except GitError:
        old = None
    if os.environ.get("GIT_EDITOR") != ":":   # git sets ":" when no editor opens (-m, -F): then a line with # is committed like any other
        message = "\n".join(x for x in message.split("\n") if not x.startswith("#"))
    return check(repo, diff, message, emails, old, "", "", words)


def check_commits(repo, revs, words):
    """Every commit on its own: what a later commit removes again would still be public in the history."""
    found = []
    for sha in git(repo, "rev-list", "--reverse", *revs, "--").split():
        parents = git(repo, "log", "-1", "--format=%P", sha).split()
        diff = git(repo, "diff-tree", "-p", *DIFF, "--no-commit-id", *([parents[0], sha] if parents else ["--root", sha]),
                   errors="surrogateescape")
        author, committer, message = git(repo, "log", "-1", "--format=%ae%x02%ce%x02%B", sha, errors="surrogateescape").split("\x02", 2)
        found += check(repo, diff, message, {author, committer}, parents[0] if parents else None, sha, sha[:9] + " ", words)
    return found


def check_ref(repo, sha, name, words):
    """What a push publishes besides commits: the name of the branch or tag, and a tag's own text and author."""
    found = scan([("name of the branch or tag", 1, name)], words)
    while git(repo, "cat-file", "-t", sha).strip() == "tag":
        head, _, text = git(repo, "cat-file", "tag", sha, errors="surrogateescape").partition("\n\n")
        found += scan([("text of the tag", i, x) for i, x in enumerate(text.split("\n"), 1)], words)
        fields = dict(x.split(" ", 1) for x in head.split("\n") if " " in x)
        found += scan([("name in the tag", 1, fields.get("tag", ""))], words)
        if "tagger" in fields and not NOREPLY.match(re.search(r"<([^>]*)>", fields["tagger"]).group(1)):
            found.append(("author-address", "author of the tag"))
        sha = fields["object"]
    return found


def refuse(found, out=print):
    out("refused: %d finding(s). The core is public; names, hosts, ids and paths of a side belong in its thin layer or its settings." % len(found))
    for rule, place in found:
        out("  %-18s %s" % (rule, place))
    return 1


def guard(repo, a, stdin=None, out=print):
    words = word_rules(word_lists(repo, a.words))
    if a.commit_msg:
        found = check_staged(repo, read(a.commit_msg) or "", words)
    elif a.range:
        found = check_commits(repo, [a.range], words)
    elif a.pre_push:
        found = []
        if stdin is None:   # git writes the names as UTF-8, a Windows pipe is read in the code page
            stdin = sys.stdin.buffer.read().decode("utf-8", "surrogateescape").splitlines()
        for line in stdin:
            _, local, name, remote = line.split()
            if not ZERO.match(local):
                found += check_ref(repo, local, name.split("/", 2)[-1], words)
                found += check_commits(repo, [local, "--not", "--remotes=" + a.pre_push] if ZERO.match(remote) else [remote + ".." + local], words)
    else:
        raise SyncError("guard needs --commit-msg, --range or --pre-push")
    return refuse(found, out) if found else 0


# the copy that installs the hook runs in it: a side's pinned, reviewed one, never what the core clone fetched last
HOOK = '#!/bin/sh\n# written by core_sync.py install-hook\nexec "%s" -I "%s" --repo "$(git rev-parse --show-toplevel)" guard %s\n'


def install_hook(repo, out=print):
    folder = os.path.join(repo, git(repo, "rev-parse", "--git-common-dir").strip(), "hooks")   # this clone's own, never a shared core.hooksPath
    for name, args in (("commit-msg", '--commit-msg "$1"'), ("pre-push", '--pre-push "$1"')):
        path = os.path.join(folder, name)
        old = read(path)
        if old is not None and "core_sync.py install-hook" not in old:
            raise SyncError("%s exists and is not ours; add the guard call to it by hand" % path)
        write(path, HOOK % (sys.executable.replace("\\", "/"), os.path.realpath(__file__).replace("\\", "/"), args))   # on Windows `python3` may be the store's stub
        os.chmod(path, 0o755)
        out("wrote %s" % path)
    try:
        shared = git(repo, "config", "core.hooksPath").strip()
    except GitError:   # not set
        shared = ""
    if shared:
        out("note: core.hooksPath is %s; git runs the hooks there, so they must call this clone's own (try a commit with a word of your list)" % shared)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--repo", default=HERE)
    ap.add_argument("--core")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("status")
    p.add_argument("--pins", metavar="REF")
    sub.add_parser("gate")
    p = sub.add_parser("update")
    p.add_argument("--ref", default="origin/main")
    p = sub.add_parser("take")
    p.add_argument("module", nargs="+")
    p.add_argument("--ref", default="HEAD")
    p.add_argument("--force", action="store_true", help="overwrite a changed copy")
    p = sub.add_parser("offer")
    p.add_argument("module")
    p.add_argument("--words", action="append")
    p = sub.add_parser("guard")
    p.add_argument("--commit-msg")
    p.add_argument("--range")
    p.add_argument("--pre-push", metavar="REMOTE")
    p.add_argument("--words", action="append")
    sub.add_parser("install-hook")
    a = ap.parse_args(argv)
    utf8_output()
    try:
        repo, core = os.path.abspath(os.path.expanduser(a.repo)), core_clone(a.core)
        if a.cmd == "status":
            return status(repo, core, pins=a.pins)
        if a.cmd == "gate":
            return gate(repo)
        if a.cmd == "guard":
            return guard(repo, a)
        if a.cmd == "install-hook":
            return install_hook(repo)
        if not core:
            raise SyncError("no core clone: --core, KIT_CORE_REPO or ~/.config/claude-shared/core-repo")
        if a.cmd == "take":
            return take(repo, core, a.module, a.ref, a.force)
        if a.cmd == "update":
            return update(repo, core, a.ref)
        return offer(repo, core, a.module, word_rules(word_lists(repo, a.words)))
    except (SyncError, GitError) as e:
        print(e, file=sys.stderr)
        return 2
    except UnicodeDecodeError as e:
        print("a file or commit is not UTF-8 text: %s" % e.reason, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
