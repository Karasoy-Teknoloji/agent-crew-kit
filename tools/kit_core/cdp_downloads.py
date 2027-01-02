"""cdp_downloads: the downloads of the tabs of a shared browser, kept in memory and told to the clients that asked for them.

A download is reported from two sides: the page's own events (Downloads.page_event), and a helper inside the browser that knows where the file was saved
(Downloads.saved). Clients hear Browser.downloadWillBegin and Browser.downloadProgress in the browser's order, the last one once the path is known. A
client that named a folder gets a copy of the file there; where the browser itself saves is not changed.

A download belongs to the label that holds its tab at the first report, and only that label's clients hear of it. One of any other tab is not recorded.

What a side passes to Downloads:
  owner(target)    (label, session) of the label that holds the tab, None when no label does; the session is only kept in the record
  clients(label)   its connected clients. Of each one send(message) is used, and `downloads`: what behavior() made of its command, None before that
  log(text)        one line for a finished download and for a copy that failed, with the label and never with a name, path or address
  keep, wait       how many records are kept, and how many seconds a finished download waits for its path"""
import asyncio
import os
import re
import shutil
import time

GUID = re.compile(r"^[A-Za-z0-9-]{1,80}$")   # it can become the name of the copy


def behavior(params):
    """The parameters of a client's Browser.setDownloadBehavior as {"behavior", "folder", "events"}, None when they are not valid."""
    kind, folder = params.get("behavior"), params.get("downloadPath")
    if kind not in ("deny", "allow", "allowAndName", "default") or (folder is not None and not (isinstance(folder, str) and os.path.isabs(folder))):
        return None
    return {"behavior": kind, "folder": folder, "events": bool(params.get("eventsEnabled"))}


def _copy(source, target):
    os.makedirs(os.path.dirname(target), exist_ok=True)
    shutil.copyfile(source, target)


class Downloads:
    """`records`: guid -> {"label", "session", "frame", "guid", "url", "name", "path", "state" (inProgress, completed, canceled), "received", "total",
    "time", ...}, the oldest first."""

    def __init__(self, owner, clients, log, keep, wait):
        self.owner, self.clients, self.log, self.keep, self.wait = owner, clients, log, keep, wait
        self.records = {}

    def _record(self, targets, guid):
        """The record of `guid`; a new one belongs to the label of the first of `targets` that has one. None when none has."""
        d = self.records.get(guid)
        if d is not None:
            return d
        target, who = next(((t, who) for t in targets if (who := self.owner(t)) is not None), (None, None))
        if who is None or not isinstance(guid, str) or not GUID.match(guid):
            return None
        d = self.records[guid] = {"label": who[0], "session": who[1], "frame": target, "guid": guid, "url": "", "name": "", "path": "", "state": "inProgress",
                                  "received": 0, "total": 0, "time": int(time.time()), "begun": set(), "ended": set(), "no_path": False}
        while len(self.records) > self.keep:
            self.records.pop(next(iter(self.records)))
        return d

    def page_event(self, target, method, params):
        """Page.downloadWillBegin or Page.downloadProgress of the tab `target`."""
        d = self._record([target], params.get("guid"))
        if d is None:
            return
        if method == "Page.downloadWillBegin":
            d["url"], d["name"] = str(params.get("url") or ""), str(params.get("suggestedFilename") or d["name"])
            d["frame"] = params.get("frameId") or d["frame"]
        else:
            d["received"], d["total"] = params.get("receivedBytes") or 0, params.get("totalBytes") or 0
            if d["state"] == "inProgress" and params.get("state") in ("completed", "canceled"):
                d["state"] = params["state"]
        self._tell(d)

    def saved(self, targets, guid, state=None, **fields):
        """The helper's report. targets: the tab of the download, then the ones that opened it. fields: url, name, path, received, total; what
        is missing, empty or of another type changes nothing."""
        d = self._record(targets, guid)
        if d is None:
            return
        for name in ("url", "name", "path"):
            if isinstance(fields.get(name), str) and fields[name]:
                d[name] = fields[name]
        for name in ("received", "total"):
            if isinstance(fields.get(name), int) and fields[name] >= 0:
                d[name] = fields[name]
        if state in ("completed", "canceled"):
            d["state"] = state
        if d["state"] == "completed" and d["path"] and "logged" not in d:
            d["logged"] = True
            self.log(f"download finished: owner={d['label']}")
        self._tell(d)

    def _tell(self, d):
        """Each client of the label hears the beginning once, the progress while it runs, and the end once."""
        if d["state"] == "completed" and not d["path"] and not d["no_path"] and "waiting" not in d:
            d["waiting"] = True   # the path normally follows within a second; a helper that did not match the download sends none

            async def give_up():
                await asyncio.sleep(self.wait)
                d["no_path"] = True
                self._tell(d)
            asyncio.get_running_loop().create_task(give_up())
        for c in self.clients(d["label"]):
            wanted = c.downloads
            if not wanted or not wanted["events"] or wanted["behavior"] == "deny" or c in d["ended"]:
                continue
            if c not in d["begun"]:
                d["begun"].add(c)
                c.send({"method": "Browser.downloadWillBegin", "params": {
                    "frameId": d["frame"], "guid": d["guid"], "url": d["url"], "suggestedFilename": d["name"]}})
            if d["state"] == "inProgress":
                c.send({"method": "Browser.downloadProgress", "params": self._progress(d)})
            elif d["state"] == "canceled" or d["path"] or d["no_path"]:
                d["ended"].add(c)
                asyncio.get_running_loop().create_task(self._end(c, d))

    @staticmethod
    def _progress(d):
        return {"guid": d["guid"], "totalBytes": d["total"], "receivedBytes": d["received"], "state": d["state"]}

    async def _end(self, c, d):
        """The last progress event, after the copy for the client's folder: named by the guid (allowAndName) or like the file (allow)."""
        params = self._progress(d)
        if d["state"] == "completed" and d["path"]:
            params["filePath"], wanted = d["path"], c.downloads
            if wanted["folder"] and wanted["behavior"] in ("allow", "allowAndName"):
                copy = os.path.join(wanted["folder"], d["guid"] if wanted["behavior"] == "allowAndName" else os.path.basename(d["path"]))
                try:
                    await asyncio.get_running_loop().run_in_executor(None, _copy, d["path"], copy)
                    params["filePath"] = copy
                except OSError as e:
                    self.log(f"download copy failed: owner={d['label']} ({type(e).__name__})")
        c.send({"method": "Browser.downloadProgress", "params": params})
