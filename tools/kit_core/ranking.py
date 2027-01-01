"""The arithmetic of a usage ranking: the daily row of a person, the order over the last seven days, and how much usage one percent of the weekly
limit buys on each plan. Where the rows come from, who sees them and the page they become are a side's.

  row      one line of a table per person and day: date, dollars of the last 24 hours, 7 and 30 days, weekly quota %, plan, limit week and its dollars,
           dollars and Mtok per model family, commits, lines, the forecast of the week, the state of the person's inbox (28 common cells). A side adds
           cells of its own after them. Columns are only ever added at the end, so a file holds rows of several lengths.
  record   the row as a dict: {<date>, "d24", "d7", "d30", <quota>, "plan", <week>, <week_usd>, "usd": {family: $}, "tok": {family: Mtok}, "commit",
           <add>, <delete>, <forecast>, <reset>, <mode>: pace mode, <end_at>, <forecast_time>, "slack", <slack_last>}; None = unknown, "—" in the row
  people   {name: [record, ...]}, the records of each person oldest first

Values a side passes to `Ranking`: its names `n` (the fields above in <>; <model_days>: a record's {day: (usd, tok)}; <person>, <previous_d7>,
<last_date> of a ranked person; <ratio>, <capacity>, <monthly>, <plan_head> of a plan, which also counts <person> and <week>), its model families
[(part of the model id, name)] and the word for the others, the plans, the word for a limit that lasts until the reset, the words of the inbox state,
the column titles of the rows it has written so far (shortest first, the last is today's), its decimal sign, and whether a row may be longer than
today's (written by a newer version; the cells it does not know are ignored then).
"""
import datetime
import re

CONTROL = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029]")
MARKUP = re.compile(r"[·|@<>`*_\[\]\\:./!#~&;()]")    # separators, mentions, links/autolinks, refs, entities, markup
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MOMENT = re.compile(r"^\d{4}-(\d\d)-(\d\d) (\d\d:\d\d)$")
MODE = re.compile(r"^[A-Za-z0-9_-]{1,16}$")
TOKENS = ("in", "out", "cr", "cw5", "cw1h")
MIN_QUOTA = 10   # a week's $-per-% is only quoted once at least this much of the limit is used (small % are mostly rounding)

day = datetime.date.fromisoformat


# ---- texts

def clean_name(s, limit=30):
    """A name safe to post: no control characters, no field separator, no @mention or markup, one line, capped."""
    return " ".join(MARKUP.sub(" ", CONTROL.sub(" ", str(s or ""))).split())[:limit].strip()


def reset_text(s):
    """`2026-11-01 12:00` -> `01.11 12:00`; "—" for anything else."""
    m = MOMENT.match(s or "")
    return "%s.%s %s" % (m.group(2), m.group(1), m.group(3)) if m else "—"


def time_text(t, zone):
    """'dd.mm HH:MM' in `zone` of an epoch or ISO string; "—" when unknown."""
    try:
        if isinstance(t, str):
            t = datetime.datetime.fromisoformat(t).timestamp()
        return datetime.datetime.fromtimestamp(t, zone).strftime("%d.%m %H:%M")
    except (TypeError, ValueError, OSError):
        return "—"


def cell(x, digits=1):
    return "—" if x is None else ("%d" % x if isinstance(x, int) else "%.*f" % (digits, x))


def number(s, kind=float):
    """The number a cell holds, None for anything else."""
    try:
        return kind(s)
    except ValueError:
        return None


def trend_text(d7, previous, new, same):
    """The change of the 7-day dollars; `new` without earlier ones, `same` below 3 %."""
    if not previous or previous <= 0:
        return new
    percent = int(round((d7 - previous) * 100.0 / previous))
    if abs(percent) < 3:
        return same
    return ("▲ +%d%%" if percent > 0 else "▼ %d%%") % percent


# ---- sums

def average(x):
    return sum(x) / len(x) if x else None


def usd_since(days, since):
    """Whole dollars of the daily cost records from the day `since` on."""
    return int(round(sum(r.get("usd", 0.0) for d, r in days.items() if d >= since)))


def _add(total, part):
    for k, v in part.items():
        total[k] = total.get(k, 0.0) + v


def _sum_known(rows, field):
    known = [r[field] for r in rows if r.get(field) is not None]
    return sum(known) if known else None


class Ranking:
    def __init__(self, names, models, other, plans, enough, inbox_states, titles, decimal=".", longer_rows=False):
        self.n, self.models, self.other, self.plans, self.enough, self.inbox_states = names, models, other, plans, enough, inbox_states
        self.titles, self.decimal, self.longer_rows = titles, decimal, longer_rows
        self.families = [a for a, _ in models] + [other]
        self.forecast_fields = (names.forecast, names.reset, names.mode, names.end_at, names.forecast_time)

    # ---- number texts
    def compact(self, x):
        """950, 12.3K, 1.2M."""
        if x < 1000:
            return "%d" % x
        return ("%.1f" % (x / 1000.0) + "K" if x < 1000000 else "%.1f" % (x / 1000000.0) + "M").replace(".", self.decimal)

    def lines_text(self, add, delete):
        """`+12.3K / −4.1K`, or "—" when the rows carry no line figures."""
        return "—" if add is None or delete is None else "+%s / −%s" % (self.compact(add), self.compact(delete))

    def usd_per_1000_lines(self, d7, add, delete):
        """7-day spend per 1000 changed lines (`$4.12`), or "—" without line figures."""
        if add is None or delete is None or add + delete <= 0:
            return "—"
        return ("$%.2f" % (d7 * 1000.0 / (add + delete))).replace(".", self.decimal)

    # ---- the models of a day
    def family(self, model):
        m = str(model).lower()
        return next((key for key, _ in self.models if key in m), self.other)

    def split(self, record):
        """({family: $}, {family: Mtoken}) of one daily cost record (all token kinds summed)."""
        usd, tok = {}, {}
        for m, v in ((record or {}).get("model") or {}).items():
            f = self.family(m)
            usd[f] = usd.get(f, 0.0) + float(v.get("usd", 0.0) or 0.0)
            tok[f] = tok.get(f, 0.0) + sum(int(v.get(k, 0) or 0) for k in TOKENS) / 1e6
        return usd, tok

    def split_days(self, days, today):
        """{day: split} of the last seven days before `today` that have a cost record; `cover` keeps those no earlier row covers."""
        last = ((day(today) - datetime.timedelta(days=i)).isoformat() for i in range(1, 8))
        return {d: self.split(days[d]) for d in last if d in days}

    # ---- the daily row
    def build(self, r, more=()):
        """The table row of a record, `more` = the side's own cells."""
        n = self.n
        h = [r[n.date], "%d" % r["d24"], "%d" % r["d7"], "%d" % r["d30"], cell(r.get(n.quota)), "$%d" % r["plan"] if r.get("plan") else "—", r.get(n.week) or "—",
             cell(r.get(n.week_usd))]
        h += ["%.1f" % r[k].get(f, 0.0) for k in ("usd", "tok") for f in self.families]
        h += [cell(r.get(k)) for k in ("commit", n.add, n.delete, n.forecast)]
        h += [r.get(k) or "—" for k in (n.reset, n.mode, n.end_at, n.forecast_time, "slack", n.slack_last)]
        return "| " + " | ".join([*h, *more]) + " |"

    def parse(self, line):
        """(record of the common cells, all cells) of a table row; (None, None) for anything else (header, separator, prose, a malformed row)."""
        n = self.n
        if not isinstance(line, str) or not line.startswith("| 20"):
            return None, None
        c = [x.strip() for x in line.strip().strip("|").split("|")]
        if self.longer_rows:
            c = c[:len(self.titles[-1])]
        if len(c) not in [len(t) for t in self.titles] or not DATE.match(c[0]):
            return None, None
        try:
            day(c[0])
        except ValueError:
            return None, None
        d24, d7, d30 = (number(x, int) for x in c[1:4])
        if None in (d24, d7, d30):
            return None, None
        k = c + [""] * 28        # a cell an old row does not have is unknown

        def moment(s):
            return s if reset_text(s) != "—" else None
        width, plan = len(self.families), number(c[5].lstrip("$"), int)
        usd, tok = ({f: number(x) or 0.0 for f, x in zip(self.families, c[i:i + width])} for i in (8, 8 + width))
        commit, add, delete, forecast = (number(x, int) for x in k[8 + 2 * width:12 + 2 * width])
        reset, mode, end_at, forecast_time, inbox, inbox_last = k[12 + 2 * width:18 + 2 * width]
        return {n.date: c[0], "d24": d24, "d7": d7, "d30": d30, n.quota: number(c[4], int), "plan": plan if plan in self.plans else None,
                n.week: c[6] if DATE.match(c[6]) else None, n.week_usd: number(c[7], int), "usd": usd, "tok": tok, "commit": commit, n.add: add, n.delete: delete,
                n.forecast: forecast, n.reset: moment(reset), n.mode: mode if MODE.match(mode) else None, n.end_at: end_at if end_at == self.enough else moment(end_at),
                n.forecast_time: moment(forecast_time), "slack": inbox if inbox in self.inbox_states else None, n.slack_last: moment(inbox_last)}, c

    def records(self, text, parse):
        """The records of a person's file, one per date (the first row of a date wins), oldest first; `parse` makes one of a line."""
        seen = {}
        for s in (text or "").splitlines():
            r = parse(s)
            if r:
                seen.setdefault(r[self.n.date], r)
        return [seen[t] for t in sorted(seen)]

    def table_head(self, titles=None):
        titles = titles or self.titles[-1]
        return "| %s |\n|%s" % (" | ".join(titles), "---|" * len(titles))

    def add_to_file(self, text, line, date, parse, quota_update=False, instead=False, late=()):
        """The person's file with `line` appended unless that date already has a row (so a second run the same day changes nothing).
        quota_update: a row of that date whose weekly % differs from the new row's is replaced in place, so a date never gets a second row.
        instead (the caller has decided that the change is real): the row of that date is replaced unconditionally, still in place.
        late: fields of the side's own cells that a later run of the day may fill in."""
        n = self.n
        old = next((r for r in self.records(text, parse) if r[n.date] == date), None)
        if old is None:
            return self._new_head(text).rstrip("\n") + "\n" + line + "\n"
        new = parse(line) or {}

        def filled(fields):
            return any(new.get(k) is not None for k in fields)
        if not (instead
                or all(old.get(k) is None for k in self.forecast_fields) and filled(self.forecast_fields)
                or old.get(n.end_at) is None and old.get(n.forecast_time) is None and filled((n.end_at, n.forecast_time))
                or new.get("commit") is not None and (old.get("commit") is None or new["commit"] > old["commit"])     # an earlier run knew no repos
                or not sum(old["usd"].values()) and sum(new.get("usd", {}).values()) > 0                               # or saw an idle day
                or quota_update and new.get(n.quota) is not None and new[n.quota] != old.get(n.quota)
                or any(old.get(k) is None and new.get(k) is not None for k in late)):
            return text
        lines = text.split("\n")
        lines[next(i for i, x in enumerate(lines) if (parse(x) or {}).get(n.date) == date)] = line
        return self._new_head("\n".join(lines))

    def _new_head(self, text):
        for titles in self.titles[:-1]:
            text = text.replace(self.table_head(titles), self.table_head(), 1)   # an old header grows the new columns
        return text

    def cover(self, record, previous, commits):
        """Fill the model columns and commits/lines of `record` for the days no earlier row of this person covers (nothing counted twice). A row dated R
        covers R-1, so today's row covers [latest earlier row date .. yesterday] and a person's first row the last 7 days.
        commits(hours) -> (commits, added, deleted lines) or None."""
        n = self.n
        today = day(record[n.date])
        since = max((d for d in (day(r[n.date]) for r in previous) if d < today), default=today - datetime.timedelta(days=7))
        if record.get(n.model_days):
            usd, tok = {}, {}
            for d, (u, t) in record[n.model_days].items():
                if since <= day(d) < today:
                    _add(usd, u)
                    _add(tok, t)
            record["usd"], record["tok"] = usd, tok
        found = commits(max(1, (today - since).days) * 24)
        if found:
            record["commit"], record[n.add], record[n.delete] = found

    # ---- the order
    def rank(self, people, today, more=(), weekly=None):
        """The people by the 7-day $ of their latest row of the last 7 days: [{<person>, "d7", <previous_d7>: of the row 7 days earlier (±1 day, nearest),
        <last_date>, the fields of that row and those of `more`, and the sums of commits and lines over the 7 days}].
        weekly(rows of the 7 days) -> the row whose quota and forecast are shown, by default the latest."""
        n = self.n
        t0, result = day(today), []
        for person, rows in people.items():
            last7 = [r for r in rows if 0 <= (t0 - day(r[n.date])).days <= 6]
            if not last7:
                continue
            last = last7[-1]
            reading = weekly(last7) if weekly else last
            ages = [((day(last[n.date]) - day(r[n.date])).days, r) for r in rows]
            earlier = min(((abs(age - 7), r[n.date], r["d7"]) for age, r in ages if 6 <= age <= 8), default=None, key=lambda a: a[:2])
            result.append({n.person: person, "d7": last["d7"], n.previous_d7: earlier[2] if earlier else None, n.last_date: last[n.date], "plan": last["plan"],
                           **{k: reading.get(k) for k in (n.quota, *self.forecast_fields)}, n.week_usd: last[n.week_usd],
                           **{k: last.get(k) for k in ("slack", n.slack_last, *more)}, **{k: _sum_known(last7, k) for k in ("commit", n.add, n.delete)}})
        return sorted(result, key=lambda r: (-r["d7"], r[n.person]))

    def change_key(self, r):
        """What makes a ranked person count as changed: weekly %, plan, pace mode, forecast %, the day the limit is projected to run out (never the hour: the
        forecast moves it every few minutes), the inbox state. Not part of it: times and dollars, which drift with the clock alone."""
        n = self.n
        end = r.get(n.end_at)
        return r.get(n.quota), r.get("plan"), r.get(n.mode), r.get(n.forecast), end if end in (None, self.enough) else end[:10], r.get("slack")

    @staticmethod
    def change(previous, new, person, texts, percent, size=6):
        """(old key, new key, [text], whether the person moved or changed the mode) from two [(name, key)] in rank order, a key = change_key and what a
        side adds. texts: of the rank, the mode, the quota and the inbox state; percent: how a side writes one; size: how many parts a key has."""
        def find(order):
            return next(((i, k) for i, (name, k) in enumerate(order, 1) if name == person), (None, None))
        (i0, k0), (i1, k1) = find(previous), find(new)
        k0, k1 = k0 or (None,) * size, k1 or (None,) * size
        parts, news = [], False
        if i0 != i1 and i1 is not None:
            parts.append(texts[0] % (i0 if i0 else "—", i1))
            news = True
        if k0[2] != k1[2] and k1[2]:
            parts.append(texts[1] % (k0[2] or "—", k1[2]))
            news = True
        if k0[0] != k1[0] and k1[0] is not None:
            parts.append(texts[2] % (percent % k0[0] if k0[0] is not None else "—", percent % k1[0]))
        if k0[5] != k1[5] and k1[5]:
            parts.append(texts[3] % (k0[5] or "—", k1[5]))
        return k0, k1, parts, news

    # ---- what one percent of the weekly limit buys
    def week_ratios(self, people):
        """[(name, week id, plan, $ per 1% of the weekly limit)]: the latest row of each person-week with a quota of at least MIN_QUOTA."""
        n, result = self.n, []
        for person, rows in people.items():
            last = {}
            for r in rows:
                if r[n.week] and r["plan"] and r[n.quota] is not None and r[n.quota] >= MIN_QUOTA and r[n.week_usd] is not None:
                    last[r[n.week]] = r
            result += [(person, w, r["plan"], r[n.week_usd] / float(r[n.quota])) for w, r in last.items()]
        return result

    def compare_plans(self, people):
        """{plan: {...}}: the mean $ per 1% of the weekly limit, the weekly capacity at 100% ($), its monthly equivalent (x30/7) and that per plan dollar,
        and of how many people and weeks. Plans without data are absent."""
        n, groups, out = self.n, {}, {}
        for person, _week, plan, ratio in self.week_ratios(people):
            groups.setdefault(plan, []).append((person, ratio))
        for plan, g in groups.items():
            ratio = average([r for _, r in g])
            out[plan] = {n.person: len({p for p, _ in g}), n.week: len(g), n.ratio: ratio, n.capacity: ratio * 100, n.monthly: ratio * 100 * 30 / 7.0,
                         n.plan_head: ratio * 100 * 30 / 7.0 / plan}
        return out

    def week_table(self, people):
        """{week id: {plan: mean $ per 1%}}."""
        t = {}
        for _person, week, plan, ratio in self.week_ratios(people):
            t.setdefault(week, {}).setdefault(plan, []).append(ratio)
        return {w: {p: average(v) for p, v in d.items()} for w, d in t.items()}

    def day_pattern(self, people):
        """{(plan, weekday 0=Mon): $ per 1% of the weekly limit that day}: from consecutive rows of one limit week, the growth of week-to-date $ over the
        growth of the limit %. The usage day is the day before the later row's date. Days with < 3 points of growth in total are left out."""
        n, sums = self.n, {}
        for rows in people.values():
            for a, b in zip(rows, rows[1:]):
                if ((day(b[n.date]) - day(a[n.date])).days != 1 or not b["plan"] or a[n.week] != b[n.week] or not b[n.week]
                        or None in (a[n.quota], b[n.quota], a[n.week_usd], b[n.week_usd])):
                    continue
                points, usd = b[n.quota] - a[n.quota], b[n.week_usd] - a[n.week_usd]
                if points < 0 or usd < 0:
                    continue
                t = sums.setdefault((b["plan"], day(a[n.date]).weekday()), [0, 0])
                t[0] += usd
                t[1] += points
        return {k: usd / float(points) for k, (usd, points) in sums.items() if points >= 3}

    def model_sums(self, people, today):
        """{name: ({family: $}, {family: Mtok})} over the rows of the last 7 days (each row = the previous calendar day)."""
        t0, out = day(today), {}
        for person, rows in people.items():
            usd, tok = {}, {}
            for r in rows:
                if 0 <= (t0 - day(r[self.n.date])).days <= 6:
                    _add(usd, r["usd"])
                    _add(tok, r["tok"])
            if usd:
                out[person] = (usd, tok)
        return out
