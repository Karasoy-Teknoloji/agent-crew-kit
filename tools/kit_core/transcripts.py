"""Finds the session transcripts of Claude Code and reads the API responses in them. No prompt or answer text gets into a result.

  <projects folder>/<project>/<session>.jsonl                                       main conversation
  <projects folder>/<project>/<session>/subagents/agent-*.jsonl                     sub-agents
  <projects folder>/<project>/<session>/subagents/workflows/<workflow>/agent-*.jsonl     sub-agents of a workflow

Claude Code copies the earlier history into the transcript of a resumed session, and the sub-agent files into its folder, so one response can
sit in several files. The key hash "k" is the same in all of them: a side decides which file owns a response and passes the others as `excluding`.

Values a side passes: the projects folder, its two words for the kinds (main conversation, sub-agent), and the name of the effort field in a
response (usage_price.py, which also says what a response holds).

A side that caches results keeps a number of its own in the cache key and raises it when a new version of this module reads differently.
"""
import json
import os

from kit_core.usage_price import finish_request, key_summary, merge_usage, new_request, read_effort, request_key, ts_epoch


def parse(path, effort_field, excluding=None):
    """Read one transcript line by line: {"reqs": [one dict per API response], "t0": first / "t1": last timestamp of the file (epoch, or None)}.
    Streaming repeats a response as several lines with a growing usage: the FINAL usage counts, taken as the per-field maximum over the lines,
    never the sum. A response has the time of its first line and the first effort that one of its lines carries.
    excluding: set of key hashes owned by another file; those responses are skipped. Corrupt or partial lines are skipped too."""
    requests = {}
    order = []
    first = last = None
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if len(line) < 3:
                continue
            try:
                o = json.loads(line)
            except ValueError:
                continue
            if not isinstance(o, dict):
                continue
            ts = o.get("timestamp")
            e = None
            if isinstance(ts, str):
                try:
                    e = ts_epoch(ts)
                except (ValueError, IndexError):
                    e = None
            if e is not None and (last is None or e > last):
                last = e
            if e is not None and (first is None or e < first):
                first = e
            if o.get("type") != "assistant" or o.get("isApiErrorMessage"):
                continue
            m = o.get("message")
            if not isinstance(m, dict):
                continue
            model = m.get("model") or ""
            if not isinstance(model, str) or not model or model.startswith("<"):
                continue
            u = m.get("usage")
            if not isinstance(u, dict):
                u = {}
            key = request_key(o, m)
            if key is None:
                continue
            kh = key_summary(key)
            if excluding and kh in excluding:
                continue
            r = requests.get(key)
            if r is None:
                r = new_request(e if e is not None else (last or 0.0), model, kh, effort_field)
                requests[key] = r
                order.append(r)
            r[effort_field] = r[effort_field] or read_effort(o)
            merge_usage(r, u)
    for r in order:
        finish_request(r)
    return {"reqs": order, "t0": first, "t1": last}


def _agent_files(folder):
    return [os.path.join(folder, n) for n in sorted(os.listdir(folder)) if n.startswith("agent-") and n.endswith(".jsonl")]


def list_files(root, kinds):
    """[(kind, path, project, session)] of every transcript below the projects folder `root`, sorted; [] when there is no such folder.
    kinds: the side's words for a main conversation and for a sub-agent (one of a workflow too)."""
    main, agent = kinds
    out = []
    if not os.path.isdir(root):
        return out
    for project in sorted(os.listdir(root)):
        folder = os.path.join(root, project)
        if not os.path.isdir(folder):
            continue
        for name in sorted(os.listdir(folder)):
            path = os.path.join(folder, name)
            if os.path.isfile(path) and name.endswith(".jsonl"):
                out.append((main, path, project, name[:-6]))
            elif os.path.isdir(path):
                agents = os.path.join(path, "subagents")
                if not os.path.isdir(agents):
                    continue
                out += [(agent, p, project, name) for p in _agent_files(agents)]
                workflows = os.path.join(agents, "workflows")
                if os.path.isdir(workflows):
                    for w in sorted(os.listdir(workflows)):
                        if os.path.isdir(os.path.join(workflows, w)):
                            out += [(agent, p, project, name) for p in _agent_files(os.path.join(workflows, w))]
    return out


def stat_signature(path):
    """[size, mtime in ns]: changes when the file does. None when it cannot be read."""
    try:
        st = os.stat(path)
        return [st.st_size, st.st_mtime_ns]
    except OSError:
        return None
