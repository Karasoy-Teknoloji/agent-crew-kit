#!/usr/bin/env python3
"""What one side of the kit has that the other side does not have yet, and whether a problem is already solved over there.

  python3 upstream_check.py [--upstream <clone>] [--ref REF] [--component NAME] [--counts] [--reverse]
  python3 upstream_check.py --find <topic or file> [--upstream <clone>] [--ref REF]

Two private repos are compared, "upstream" and "kit". The name map between them is a data file of the side that runs this (--data), never
part of the core. Two formats are read: `components` (name, `ported`, `map` of [upstream pattern, kit pattern]) and a rename table with
`paths` / `dirs` (old name -> new name). Patterns are fnmatch patterns on repo-relative paths; `*` also matches "/".
Both clones are read with `git log`, `git ls-tree` and `git grep` only: nothing is fetched, checked out or written (fetch first).

Forward, per component: the upstream commits since the component's `ported` commit that touch its upstream paths, then the upstream
files that no component maps and no company-only pattern covers. Reverse, per component: the kit files changed since `kit_baseline`
by commits without an `Upstream-port:` trailer (a commit that ports upstream work must carry that trailer). A component with
`"core": true` holds the thin layers over core modules: nothing is ported between them any more, only --find still reads their map.
--find: the files of either side whose path, or whose text, holds the topic, each with its counterpart and the core module it already
is (tools/kit_core.lock.json), then the newest commits of both sides on those files or with the topic in the subject. Exit code 0 found,
1 nothing found, 2 error. Stdlib only.
"""
import argparse
import json
import os
import sys
from fnmatch import fnmatchcase

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(__file__))))  # python -I drops the script dir
from kit_core import hidden  # noqa: E402

KIT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
DATA = os.path.join(KIT, "tools", "upstream.json")
MANIFEST = "tools/kit_core/manifest.json"   # in the core only
LOCK = "tools/kit_core.lock.json"   # the pin of the core modules a repo uses (written by core_sync.py)
FIND_FILES, FIND_COMMITS = 12, 8    # lines --find prints per list
TRAILER = "Upstream-port:"


class GitError(Exception):
    pass


def git(repo, *args, errors="replace"):
    """git's output with LF line ends. A lone CR stays what it is: text mode would make a line of its own of what follows it."""
    r = hidden.run(["git", "-c", "core.quotePath=false", "-C", str(repo), *args], capture_output=True, timeout=300)
    if r.returncode != 0:
        raise GitError("git %s in %s: %s" % (args[0], repo, r.stderr.decode("utf-8", "replace").strip()))
    return r.stdout.decode("utf-8", errors).replace("\r\n", "\n")


def utf8_output():
    """A Windows console code page cannot print every commit subject: replace what does not fit instead of failing."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def matches(path, patterns):
    return any(fnmatchcase(path, p) for p in patterns)


def commits(repo, since, ref):
    """[(short sha, subject, body, [files])] of the non-merge commits in since..ref, newest first."""
    out = git(repo, "log", "--no-merges", "--no-renames", "--name-only", "--format=%x01%h%x02%s%x02%b%x02", since + ".." + ref, "--")
    result = []
    for chunk in out.split("\x01")[1:]:
        sha, subject, body, files = chunk.split("\x02")
        result.append((sha, subject, body, [f for f in files.split("\n") if f]))
    return result


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def company_only(data):
    return [p for group in data["company_only"] for p in group["paths"]]


def side(component, index):
    """The patterns of one side of the name map: 0 upstream, 1 kit (a null side has no counterpart there)."""
    return [pair[index] for pair in component["map"] if pair[index]]


def both_names(component):
    """The upstream patterns, and the kit's names too: an upstream that renames its files to the kit's names stays mapped before, during and
    after the rename."""
    return side(component, 0) + side(component, 1)


def forward(data, repo, ref, only=None):
    """([(component, [commits])], [unmapped upstream files], number of distinct pending commits)."""
    skip = company_only(data)
    cache, rows, distinct = {}, [], set()
    for c in data["components"]:
        if c.get("core") or only and c["name"] != only:
            continue
        since = c["ported"]
        if since not in cache:
            cache[since] = commits(repo, since, ref)
        pats = both_names(c)
        pending = [x for x in cache[since] if any(matches(f, pats) and not matches(f, skip) for f in x[3])]
        distinct.update(x[0] for x in pending)
        rows.append((c, pending))
    mapped = [p for c in data["components"] for p in both_names(c)]
    unmapped = [f for f in git(repo, "ls-tree", "-r", "--name-only", ref).split("\n")
                if f and not matches(f, mapped) and not matches(f, skip)]
    return rows, unmapped, len(distinct)


def reverse(data, kit, ref="HEAD", only=None):
    """[(component name, [kit files changed by kit-first commits])]; "(unmapped)" holds the files outside every component."""
    own = [x for x in commits(kit, data["kit_baseline"], ref)
           if not any(line.startswith(TRAILER) for line in x[2].split("\n"))]
    changed = {f for x in own for f in x[3]}
    present = set(git(kit, "ls-tree", "-r", "--name-only", ref).split("\n"))
    changed &= present
    rows, seen = [], set()
    for c in data["components"]:
        files = sorted(f for f in changed if matches(f, side(c, 1)))
        seen.update(files)
        if files and not c.get("core") and (not only or c["name"] == only):
            rows.append((c["name"], files))
    rest = sorted(f for f in changed - seen if not matches(f, data.get("kit_only", [])))
    if rest and not only:
        rows.append(("(unmapped)", rest))
    return rows


def pairs(data):
    """[(upstream pattern, kit pattern or None)] of either format of the name map."""
    if "components" in data:
        return [tuple(pair) for c in data["components"] for pair in c["map"]]
    return list(data.get("paths", {}).items()) + [(a + "/*", b + "/*") for a, b in data.get("dirs", {}).items()]


def counterparts(path, name_map, index, there):
    """The files of the other side that stand for `path` (`index`: the side `path` is on, 0 upstream, 1 kit). An exact pair wins over a
    pattern; of a `dir/*` pair the file with the same tail is taken when it exists, else the pattern itself is the answer."""
    exact, loose = [], []
    for pair in name_map:
        mine, other = pair[index], pair[1 - index]
        if not mine or not other or not fnmatchcase(path, mine):
            continue
        if mine == path and "*" not in other:
            exact.append(other)
        elif mine.endswith("*") and other.endswith("*") and other[:-1] + path[len(mine) - 1:] in there:
            exact.append(other[:-1] + path[len(mine) - 1:])
        else:
            loose.append(other)
    if not exact and not loose and path in there:
        exact.append(path)
    return list(dict.fromkeys(exact or loose))


def core_modules(repo, ref):
    """{file: "module version"} of the core modules in `repo`, the thin layers over them included: from its lock file, in the core itself
    from the manifest; {} with neither."""
    try:
        listed = json.loads(git(repo, "show", ref + ":" + MANIFEST))["modules"]
        return {"tools/kit_core/" + f: "%s %s" % (name, m["version"]) for name, m in listed.items() for f in m["files"]}
    except (GitError, ValueError, KeyError):
        pass
    try:
        lock = json.loads(git(repo, "show", ref + ":" + LOCK))
    except (GitError, ValueError):
        return {}
    out = {}
    for name, m in lock.get("modules", {}).items():
        for f in list(m.get("files", {})) + list(m.get("layers", [])):
            out[f] = "%s %s" % (name, m.get("version"))
    return out


def grep_files(repo, ref, topic):
    """{path: matching lines} of a case-insensitive fixed-string search in the text files of `ref`."""
    try:
        out = git(repo, "grep", "-I", "-i", "-c", "-F", "-e", topic, ref, "--")
    except GitError:      # exit code 1: no match
        return {}
    hits = {}
    for line in out.splitlines():
        path, _, n = line[len(ref) + 1:].rpartition(":")
        hits[path] = int(n)
    return hits


def recent(repo, ref, topic, files):
    """The newest commits of `ref` that touch `files` or have the topic in the subject: ["sha date subject"]."""
    seen = {}
    if files:
        for line in git(repo, "log", "-n", str(FIND_COMMITS), "--no-merges", "--format=%ct %h %cs %s", ref, "--", *files).splitlines():
            seen[line.split()[1]] = line
    for line in git(repo, "log", "-n", str(FIND_COMMITS), "--no-merges", "-i", "-F", "--grep", topic, "--format=%ct %h %cs %s", ref, "--").splitlines():
        seen[line.split()[1]] = line
    newest = sorted(seen.values(), key=lambda x: -int(x.split(" ", 1)[0]))[:FIND_COMMITS]
    return [x.split(" ", 1)[1] for x in newest]


def find(topic, data, repos, refs):
    """Is it solved on the other side? ([(upstream file, kit file, core module or "")], [upstream commits], [kit commits]). Files whose
    path holds the topic come first, then the files with the most matching lines."""
    name_map = pairs(data)
    trees = [set(git(r, "ls-tree", "-r", "--name-only", ref).splitlines()) for r, ref in zip(repos, refs)]
    core = [core_modules(r, ref) for r, ref in zip(repos, refs)]
    score = {}

    def same_module(f, i):
        """The other side's layers over the core module `f` belongs to, else the module's file there."""
        name = core[i].get(f, "").split(" ")[0]
        there = [g for g, m in core[1 - i].items() if name and m.split(" ")[0] == name]
        return [g for g in there if not g.startswith("tools/kit_core/")] or [g for g in there if g == "tools/kit_core/%s.py" % name]
    for i in (0, 1):
        hits = grep_files(repos[i], refs[i], topic)
        for f in trees[i]:
            named = topic.lower() in f.lower()
            if not named and f not in hits:
                continue
            others = counterparts(f, name_map, i, trees[1 - i]) or same_module(f, i) or [None]
            for other in others:
                row = (f, other) if i == 0 else (other, f)
                if None in row or "*" in row[1 - i]:   # one-sided: do not repeat a file that already has an exact partner
                    if any(f == k[i] for k in score):
                        continue
                score[row] = max(score.get(row, (False, 0)), (named, hits.get(f, 0)))
    top = sorted(score, key=lambda k: (not score[k][0], -score[k][1], str(k)))[:FIND_FILES]
    rows = [(a, b, core[0].get(a) or core[1].get(b) or "") for a, b in top]
    touched = [[f for f in dict.fromkeys(k[i] for k in top if score[k][0]) if f and "*" not in f] for i in (0, 1)]
    return rows, recent(repos[0], refs[0], topic, touched[0]), recent(repos[1], refs[1], topic, touched[1])


def print_find(topic, result):
    rows, up, kit = result
    if not rows and not up and not kit:
        print("%s: nothing on either side" % topic)
        return 1
    for a, b, module in rows:
        print("%s  <->  %s%s" % (a or "(not there)", b or "(not there)", "   [core: %s]" % module if module else ""))
    for name, lines in (("upstream", up), ("kit", kit)):
        print("newest commits, %s: %d" % (name, len(lines)))
        print("".join("  %s\n" % x for x in lines), end="")
    return 0


def main(argv=None, kit=KIT, data=DATA, upstream=None, ref=None, kit_ref="HEAD"):
    """The command line. A layer passes its own clone paths and name map."""
    utf8_output()
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--upstream", help="path of the upstream clone")
    ap.add_argument("--ref", help="upstream ref (default: `ref` of the data file)")
    ap.add_argument("--component", help="only this component")
    ap.add_argument("--counts", action="store_true", help="no commit or file lines")
    ap.add_argument("--reverse", action="store_true", help="the kit's own changes upstream does not have")
    ap.add_argument("--find", metavar="TOPIC", help="a topic or a file: where is it on both sides")
    ap.add_argument("--data", default=data)
    ap.add_argument("--kit", default=kit)
    ap.add_argument("--kit-ref", default=kit_ref)
    a = ap.parse_args(argv)
    data = load(a.data)
    repo = os.path.expanduser(a.upstream or os.environ.get("KIT_UPSTREAM_REPO") or upstream or "")
    if a.find:
        if not repo or not a.kit:
            print("both clones are needed: --upstream and --kit", file=sys.stderr)
            return 2
        try:
            return print_find(a.find, find(a.find, data, (repo, os.path.expanduser(a.kit)),
                                           (a.ref or ref or data.get("ref") or "origin/main", a.kit_ref)))
        except GitError as e:
            print(e, file=sys.stderr)
            return 2
    if "components" not in data:
        print("this name map has no components: only --find works with it", file=sys.stderr)
        return 2
    if a.component and a.component not in [c["name"] for c in data["components"]]:
        print("unknown component: " + a.component, file=sys.stderr)
        return 2
    try:
        if a.reverse:
            for name, files in reverse(data, a.kit, a.kit_ref, a.component):
                print("%s: %d files" % (name, len(files)))
                if not a.counts:
                    print("".join("  %s\n" % f for f in files), end="")
            return 0
        if not repo:
            print("no upstream clone: --upstream or KIT_UPSTREAM_REPO", file=sys.stderr)
            return 2
        ref = a.ref or ref or data["ref"]
        rows, unmapped, distinct = forward(data, repo, ref, a.component)
    except GitError as e:
        print(e, file=sys.stderr)
        return 2
    print("upstream %s: %d commits not ported" % (ref, distinct))
    for c, pending in sorted(rows, key=lambda r: -len(r[1])):
        print("%s: %d (ported %s)" % (c["name"], len(pending), c["ported"]))
        if not a.counts:
            for sha, subject, _, _ in pending:
                print("  %s %s" % (sha, subject))
    if not a.component:
        print("unmapped upstream files: %d" % len(unmapped))
        if not a.counts:
            print("".join("  %s\n" % f for f in unmapped), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
