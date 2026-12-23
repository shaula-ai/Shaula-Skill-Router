"""Hosted skill search: the MCP tools over HTTP and a small JSON API, behind keys with a daily limit.

    shaula-online --index-dir DIR --data-dir DIR [--host 127.0.0.1] [--port 8765] [--allowed-host NAME ...]
    shaula-online --data-dir DIR --add-key NAME [--daily 500] [--admin]      prints the new key once
    shaula-online --data-dir DIR --export-searches OUT.jsonl                 the kept searches, one per line

    POST /v1/search       {"query": ..., "query_alt": ..., "k": 8, "more": 12}
                          optional "message" and "message_alt": the person's own words, searched too
    GET  /v1/skills/{id}
    GET  /v1/variants?name=NAME   every skill of that name (what the list_variants tool returns)
    GET  /v1/stats        admin keys only
    POST /v1/report       no key; only with --keep-reports > 0: one usage report from a client (telemetry.py)
    GET  /dashboard       no key; a page with no data in it, which reads /v1/stats with an admin key
    GET  /health          no key
    POST /v1/signup       no key; only with --open-signup: {"accept_terms": true} -> a new free key
    /v1/submissions       only with --accept-submissions: authors send their skills for review (see submissions.py)
    /mcp                  the same tools for MCP clients (streamable HTTP)

Every request but /health, /dashboard and /v1/report carries "Authorization: Bearer <key>".

What is kept, in DATA_DIR/online.sqlite: a hash of each key with its limit, how many calls each
key made per day, and daily counters: searches by language, searches with no result, the category
of each skill shown and of each skill fetched, and response times in five bands.

During the test phase (--keep-searches DAYS, default 180; 0 turns it off) each search is kept too:
its day, its wording (query, query_alt, message, message_alt), the skills it returned in full and
how long it took, and each skill opened after it with the place it had. A kept search never sits
beside a key, a key's name or an address: which search a key made last is held in memory only, to
link a get_skill to the search before it, and is lost on restart. Kept searches older than DAYS are
deleted. Addresses are never written anywhere.

Usage reports (--keep-reports DAYS, default 180; 0 closes /v1/report) come from clients that search
on their own machine. Each keeps its day, event, version, milliseconds, the skill names it lists
and the rank of an opened skill. A name the catalog does not have is kept as "(unknown)", so a
report can never bring free text in. The sender's address is used, as a salted hash held in memory
for the current hour only, to cap how many reports one address sends; it is never written.

Needs the optional dependency: pip install "shaula-skill-router[online]"
"""
import argparse
import contextvars
import hashlib
import json
import re
import secrets
import sqlite3
import sys
import threading
import time
from collections import defaultdict
from pathlib import Path

from .router import SkillRouter

DB_NAME = "online.sqlite"
REPORT_BYTES = 4096          # one report is about 300 bytes
SIDES = ("offered", "control")   # hosted.GROUPS: the sides of an A/B test a report may name
REPORTS_PER_ADDRESS = 600    # an hour
REPORTS_PER_HOUR = 50000     # from everyone together, so the disk cannot be filled
OWN_SKILL, UNKNOWN = "(own skill)", "(unknown)"
_VERSION = re.compile(r"[0-9A-Za-z.+-]{0,32}")
BANDS = ((100, "under 100 ms"), (250, "100-250 ms"), (500, "250-500 ms"), (1000, "500-1000 ms"))

_caller = contextvars.ContextVar("caller", default=None)


class Refused(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def _hash(key):
    return hashlib.sha256(key.encode()).hexdigest()


def _today():
    return time.strftime("%Y-%m-%d", time.gmtime())


class Store:
    """Keys, per-key daily usage and anonymous counters in one SQLite file."""

    def __init__(self, data_dir, keep_days=0, report_days=0):
        Path(data_dir).mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(Path(data_dir) / DB_NAME, check_same_thread=False)
        # Every search writes here three times, one at a time. With the default journal each
        # write waited for the disk (measured: 380 ms a search on a desktop disk); a write-ahead
        # log syncs at checkpoints instead. A power cut can lose the last few counts, never the file.
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.executescript("""
            CREATE TABLE IF NOT EXISTS keys (hash TEXT PRIMARY KEY, name TEXT, daily INTEGER, admin INTEGER);
            CREATE TABLE IF NOT EXISTS usage (day TEXT, hash TEXT, calls INTEGER, PRIMARY KEY (day, hash));
            CREATE TABLE IF NOT EXISTS counts (day TEXT, metric TEXT, label TEXT, n INTEGER,
                                               PRIMARY KEY (day, metric, label));
            CREATE TABLE IF NOT EXISTS searches (id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT, texts TEXT,
                                                 results TEXT, ms INTEGER);
            CREATE TABLE IF NOT EXISTS opened (day TEXT, search INTEGER, skill INTEGER, name TEXT, rank INTEGER);
            CREATE TABLE IF NOT EXISTS reports (day TEXT, event TEXT, version TEXT, ms INTEGER, results TEXT,
                                                skill TEXT, rank INTEGER, side TEXT);
            CREATE INDEX IF NOT EXISTS searches_day ON searches (day);
            CREATE INDEX IF NOT EXISTS opened_day ON opened (day);
            CREATE INDEX IF NOT EXISTS reports_day ON reports (day);
        """)
        self.keep_days, self.report_days = keep_days, report_days
        self._senders = {}       # hour -> {salted address hash: reports}; memory only, never written
        self._salt = secrets.token_bytes(16)
        self._signups = {}       # new free keys made this hour, to slow down mass sign-ups
        self._last = {}          # key hash -> (search id, result ids); memory only, never written
        self._purged = 0.0

    def signup(self, daily, per_hour):
        """A free key under the next number ("free-000001"): no name, email or address is asked or kept."""
        hour = time.strftime("%Y-%m-%dT%H", time.gmtime())
        with self._lock:
            made = self._signups.get(hour, 0)
            if made >= per_hour:
                raise Refused(429, "Too many new keys this hour; try again later.")
            self._signups = {hour: made + 1}
            number = self._db.execute("SELECT COUNT(*) FROM keys WHERE name LIKE 'free-%'").fetchone()[0] + 1
        label = f"free-{number:06d}"
        return {"key": self.add_key(label, daily), "label": label, "daily": daily}

    def add_key(self, name, daily, admin=False):
        key = "shaula_" + secrets.token_urlsafe(24)
        with self._lock, self._db:
            self._db.execute("INSERT INTO keys VALUES (?, ?, ?, ?)", (_hash(key), name, daily, int(admin)))
        return key

    def key(self, key):
        with self._lock:
            row = self._db.execute("SELECT hash, daily, admin FROM keys WHERE hash = ?", (_hash(key),)).fetchone()
        return row and {"hash": row[0], "daily": row[1], "admin": bool(row[2])}

    def charge(self, caller):
        """Count one call for this key; refuse it once the key has used up its day."""
        day = _today()
        with self._lock, self._db:
            used = self._db.execute("SELECT calls FROM usage WHERE day = ? AND hash = ?",
                                    (day, caller["hash"])).fetchone()
            if used and used[0] >= caller["daily"]:
                raise Refused(429, f"Daily limit of {caller['daily']} calls reached; it resets at 00:00 UTC.")
            self._db.execute("INSERT INTO usage VALUES (?, ?, 1) ON CONFLICT (day, hash) DO UPDATE SET calls = calls + 1",
                             (day, caller["hash"]))

    def count(self, pairs):
        day = _today()
        with self._lock, self._db:
            self._db.executemany("INSERT INTO counts VALUES (?, ?, ?, 1) ON CONFLICT (day, metric, label) "
                                 "DO UPDATE SET n = n + 1", [(day, metric, label) for metric, label in pairs])

    def keep_search(self, caller, texts, results, ms):
        """Keep one search's wording and results, unlinked from the key (see the module docstring)."""
        if self.keep_days <= 0:
            return
        full = [r for r in results if isinstance(r, dict) and "brief" not in r]
        wording = {name: text for name, text in (texts or {}).items() if text}
        with self._lock, self._db:
            self._purge()
            row = self._db.execute("INSERT INTO searches (day, texts, results, ms) VALUES (?, ?, ?, ?)",
                                   (_today(), json.dumps(wording, ensure_ascii=False),
                                    json.dumps([[r.get("id"), r.get("name")] for r in full], ensure_ascii=False),
                                    round(ms))).lastrowid
        if caller:
            if len(self._last) >= 10000:
                self._last.pop(next(iter(self._last)))
            self._last[caller["hash"]] = (row, [r.get("id") for r in full])

    def keep_opened(self, caller, detail):
        """Keep a get_skill: which skill, and its place in the same key's last search, if any."""
        if self.keep_days <= 0 or not isinstance(detail, dict):
            return
        search, ids = self._last.get(caller["hash"], (None, [])) if caller else (None, [])
        rank = ids.index(detail.get("id")) + 1 if detail.get("id") in ids else None
        with self._lock, self._db:
            self._purge()
            self._db.execute("INSERT INTO opened VALUES (?, ?, ?, ?, ?)",
                             (_today(), search if rank else None, detail.get("id"), detail.get("name"), rank))

    def _purge(self):
        if time.time() - self._purged < 3600:
            return
        for table, days in (("searches", self.keep_days), ("opened", self.keep_days), ("reports", self.report_days)):
            if days > 0:
                cutoff = time.strftime("%Y-%m-%d", time.gmtime(time.time() - days * 86400))
                self._db.execute(f"DELETE FROM {table} WHERE day < ?", (cutoff,))
        try:   # a file from before A/B sides were kept
            self._db.execute("ALTER TABLE reports ADD COLUMN side TEXT")
        except sqlite3.OperationalError:
            pass
        self._purged = time.time()

    def add_report(self, report, sender):
        """Keep one usage report (already cleaned by clean_report). sender is the client address:
        hashed with a salt that lives in memory, counted for this hour, and never written."""
        hour = time.strftime("%Y-%m-%dT%H", time.gmtime())
        who = hashlib.sha256(self._salt + (sender or "").encode()).hexdigest()
        with self._lock:
            counts = self._senders.get(hour)
            if counts is None:
                counts = self._senders = {hour: {}}
                counts = counts[hour]
            if counts.get(who, 0) >= REPORTS_PER_ADDRESS or sum(counts.values()) >= REPORTS_PER_HOUR:
                raise Refused(429, "Too many reports this hour.")
            counts[who] = counts.get(who, 0) + 1
            with self._db:
                self._purge()
                event, version, ms, results, skill, rank, *side = report
                self._db.execute("INSERT INTO reports VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                                 (_today(), event, version, ms,
                                  None if results is None else json.dumps(results, ensure_ascii=False), skill, rank,
                                  side[0] if side else None))

    def report_stats(self, since):
        """What the usage reports since that day say: per day, timing, names and ranks."""
        db = self._db
        with self._lock:
            daily = db.execute("SELECT day, event, COUNT(*), SUM(results = '[]') FROM reports WHERE day >= ? "
                               "GROUP BY day, event ORDER BY day", (since,)).fetchall()
            timing = {event: _spread([ms for (ms,) in db.execute(
                "SELECT ms FROM reports WHERE event = ? AND day >= ? ORDER BY ms", (event, since))])
                for event in ("search", "get")}
            shown = db.execute("SELECT j.value, COUNT(*) FROM reports, json_each(reports.results) AS j "
                               "WHERE reports.event = 'search' AND reports.day >= ? GROUP BY j.value "
                               "ORDER BY COUNT(*) DESC LIMIT 20", (since,)).fetchall()
            opened = db.execute("SELECT skill, COUNT(*), AVG(rank) FROM reports WHERE event = 'get' AND day >= ? "
                                "GROUP BY skill ORDER BY COUNT(*) DESC LIMIT 20", (since,)).fetchall()
            ranks = db.execute("SELECT rank, COUNT(*) FROM reports WHERE event = 'get' AND day >= ? "
                               "GROUP BY rank ORDER BY rank", (since,)).fetchall()
            versions = db.execute("SELECT version, COUNT(*) FROM reports WHERE day >= ? GROUP BY version "
                                  "ORDER BY COUNT(*) DESC", (since,)).fetchall()
            sides = db.execute("SELECT side, event, COUNT(*), SUM(results = '[]') FROM reports WHERE day >= ? "
                               "AND side IS NOT NULL GROUP BY side, event", (since,)).fetchall()
        groups = defaultdict(dict)   # the two sides of an A/B test, when reports name one
        for side, event, n, empty in sides:
            groups[side][event] = n
            if event == "search":
                groups[side]["no result"] = empty or 0
        days = defaultdict(dict)
        for day, event, n, empty in daily:
            days[day][event] = n
            if event == "search":
                days[day]["no result"] = empty or 0
        return {"daily": days, "ms": timing, "shown": [[name, n] for name, n in shown],
                "opened": [[name, n, avg and round(avg, 2)] for name, n, avg in opened],
                "rank": {("not in results" if rank is None else str(rank)): n for rank, n in ranks},
                "versions": dict(versions), "groups": groups}

    def export_searches(self):
        """Each kept search with the skills opened after it, oldest first."""
        with self._lock:
            searches = self._db.execute("SELECT id, day, texts, results, ms FROM searches ORDER BY id").fetchall()
            opened = self._db.execute("SELECT search, skill, name, rank FROM opened WHERE search IS NOT NULL").fetchall()
        picks = defaultdict(list)
        for search, skill, name, rank in opened:
            picks[search].append({"id": skill, "name": name, "rank": rank})
        return [{"day": day, **json.loads(texts), "results": json.loads(results), "ms": ms, "opened": picks[row]}
                for row, day, texts, results, ms in searches]

    def stats(self, days):
        since = time.strftime("%Y-%m-%d", time.gmtime(time.time() - (days - 1) * 86400))
        with self._lock:
            rows = self._db.execute("SELECT metric, label, SUM(n) FROM counts WHERE day >= ? GROUP BY metric, label "
                                    "ORDER BY metric, SUM(n) DESC", (since,)).fetchall()
            keys = self._db.execute("SELECT COUNT(DISTINCT hash), COALESCE(SUM(calls), 0) FROM usage WHERE day >= ?",
                                    (since,)).fetchone()
            daily = self._db.execute("SELECT day, label, n FROM counts WHERE metric = 'searches' AND day >= ? "
                                     "ORDER BY day", (since,)).fetchall()
            ms = [m for (m,) in self._db.execute("SELECT ms FROM searches WHERE day >= ? ORDER BY ms", (since,))]
            opened = self._db.execute("SELECT name, COUNT(*), AVG(rank) FROM opened WHERE day >= ? GROUP BY name "
                                      "ORDER BY COUNT(*) DESC LIMIT 20", (since,)).fetchall()
        out = defaultdict(dict)
        for metric, label, n in rows:
            out[metric][label] = n
        days = defaultdict(dict)
        for day, label, n in daily:
            days[day][label] = n
        hosted = {"daily": days, "search_ms": _spread(ms),
                  "opened": [[name, n, avg and round(avg, 2)] for name, n, avg in opened]}
        return {"since": since, "active_keys": keys[0], "calls": keys[1], **out, "hosted": hosted,
                "reports": self.report_stats(since)}


def _spread(values):
    """Count, median and 95th percentile of sorted milliseconds (kept searches or reports)."""
    if not values:
        return {"n": 0, "median": None, "p95": None}
    return {"n": len(values), "median": values[len(values) // 2],
            "p95": values[min(len(values) - 1, int(len(values) * 0.95))]}


def clean_report(body, known):
    """The fields of one report that are kept, or ValueError. known(name) says whether the catalog
    has a skill of that name; any other name becomes "(unknown)", so no free text is ever kept."""
    event, ms, version = body.get("event"), body.get("ms"), body.get("version", "")
    if event not in ("search", "get"):
        raise ValueError("event must be search or get.")
    if type(ms) is not int or not 0 <= ms <= 600000:
        raise ValueError("ms must be a whole number of milliseconds.")
    if not isinstance(version, str) or not _VERSION.fullmatch(version):
        raise ValueError("version is not a version.")

    side = body.get("group")
    if side is not None and side not in SIDES:
        raise ValueError("group is not a side of the test.")

    def name(value):
        if not isinstance(value, str) or len(value) > 200:
            raise ValueError("A skill name must be text.")
        return value if value == OWN_SKILL or known(value) else UNKNOWN

    if event == "search":
        results = body.get("results", [])
        if not isinstance(results, list) or len(results) > 50:
            raise ValueError("results must be a list of at most 50 names.")
        return event, version, ms, [name(n) for n in results], None, None, side
    rank = body.get("rank")
    if rank is not None and (type(rank) is not int or not 1 <= rank <= 50):
        raise ValueError("rank must be 1-50.")
    return event, version, ms, None, name(body.get("skill")), rank, side


def _sender(scope):
    """The client address. Behind the reverse proxy on this machine (deploy/Caddyfile) every request
    comes from loopback, and the proxy puts the real address last in X-Forwarded-For."""
    client = (scope.get("client") or ("", 0))[0]
    if client in ("127.0.0.1", "::1"):
        forwarded = dict(scope["headers"]).get(b"x-forwarded-for", b"").decode("latin-1")
        if forwarded.strip():
            return forwarded.split(",")[-1].strip()
    return client


def _band(ms):
    return next((label for limit, label in BANDS if ms < limit), "1000 ms or more")


def recorder(store, router):
    """record(kind, result, ms, texts) for mcp_server.build: turns one served call into counters,
    and during the test phase keeps the search itself (texts: query, query_alt, message, message_alt)."""
    def category(row):
        return router.describe(row, include_danger=False).get("category") or "uncategorised"

    def record(kind, result, ms, texts=None):
        texts = texts if isinstance(texts, dict) else {"query": texts}
        if kind == "search":      # the results shown in full; a search result does not carry its category
            store.count([("search_ms", _band(ms)), ("searches", "with results" if result else "no result"),
                         ("language", language(texts.get("query"))),
                         *(("shown", category(r["id"])) for r in result if "description" in r)])
            store.keep_search(_caller.get(), texts, result, ms)
        elif kind == "get":
            store.count([("get_ms", _band(ms)), ("used", result.get("category") or "uncategorised")])
            store.keep_opened(_caller.get(), result)
    return record


def language(query):
    return "zh" if re.search(r"[㐀-鿿]", query or "") else "other"


def build_app(router, store, problem=None, allowed_hosts=(), signup_daily=0, signups_per_hour=60, terms_url="",
              submissions=None, servers=None):
    """The ASGI app: /health, /v1/*, and the MCP endpoint at /mcp. signup_daily > 0 opens
    /v1/signup, which gives anyone a free key with that daily limit once they accept the terms.
    submissions (a submissions.Submissions) opens /v1/submissions and /v1/admin/submissions.
    servers (a SkillRouter over an index of MCP servers) opens /v1/mcp/search and the MCP tool
    search_mcp_servers."""
    import contextlib

    from mcp.server.transport_security import TransportSecuritySettings
    from starlette.applications import Starlette
    from starlette.responses import JSONResponse
    from starlette.routing import Mount, Route

    from . import mcp_server

    router = OneAtATime(router)
    record = recorder(store, router)

    def find_servers(query, alt, k):
        return mcp_server.server_results(servers.search(query, alt=alt, k=k, details=True, more=0,
                                                        include_danger=False))

    def guard():
        caller = _caller.get()
        if caller is None:
            raise Refused(401, "Missing key.")
        store.charge(caller)

    def serve(kind, call, query=None):
        if problem:
            raise Refused(503, problem)
        guard()
        started = time.perf_counter()
        result = call()
        record(kind, result, (time.perf_counter() - started) * 1000, query)
        return result

    def answer(fn):
        async def endpoint(request):
            from starlette.concurrency import run_in_threadpool
            try:
                return JSONResponse(await run_in_threadpool(fn, request, await _body(request)))
            except (Refused, ValueError, TypeError) as exc:      # a submissions.Refused carries its status too
                return JSONResponse({"error": str(exc)}, status_code=getattr(exc, "status", 400))
        return endpoint

    async def _body(request):
        if request.method != "POST":
            return {}
        try:
            body = json.loads(await request.body() or b"{}")
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise ValueError("The request body must be a JSON object.")
        return body

    def search(request, body):
        query, k, more = body.get("query"), body.get("k", 8), body.get("more", 12)
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query is required.")
        if type(k) is not int or not 1 <= k <= 50 or type(more) is not int or not 0 <= more <= 50:
            raise ValueError("k must be 1-50 and more 0-50.")
        also = [body.get(name) for name in ("message", "message_alt")]
        if any(text is not None and not isinstance(text, str) for text in also):
            raise ValueError("message and message_alt must be text.")
        texts = {"query": query, "query_alt": body.get("query_alt"), "message": also[0], "message_alt": also[1]}
        return serve("search", lambda: router.search(query, alt=body.get("query_alt") or None, k=k,
                                                     details=True, more=more, include_danger=False,
                                                     also=[text for text in also if text]), texts)

    def mcp_search(request, body):
        query, k = body.get("query"), body.get("k", 8)
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query is required.")
        if type(k) is not int or not 1 <= k <= 20:
            raise ValueError("k must be 1-20.")
        alt = body.get("query_alt")
        if alt is not None and not isinstance(alt, str):
            raise ValueError("query_alt must be text.")
        return serve("search_mcp", lambda: find_servers(query, alt or None, k))

    def skill(request, body):
        return serve("get", lambda: router.describe(int(request.path_params["id"]), include_danger=False))

    def variants(request, body):
        name = request.query_params.get("name", "")
        if not name.strip() or len(name) > 200:
            raise ValueError("name is required.")
        return serve("variants", lambda: router.variants(name, include_danger=False))

    def stats(request, body):
        caller = _caller.get()
        if not (caller and caller["admin"]):
            raise Refused(403, "This key cannot read statistics.")
        return store.stats(max(1, min(int(request.query_params.get("days", 30)), 365)))

    names = []

    def known(name):
        if not names:      # the catalog's names, loaded at the first report
            names.append(router.names() if hasattr(router, "names") else set())
        return name.casefold() in names[0]

    async def report(request):
        from starlette.concurrency import run_in_threadpool
        try:
            raw = await request.body()
            if len(raw) > REPORT_BYTES:
                raise Refused(413, "A report is at most 4 KB.")
            body = json.loads(raw or b"{}")
            if not isinstance(body, dict):
                raise ValueError("The request body must be a JSON object.")
            cleaned = await run_in_threadpool(clean_report, body, known)
            store.add_report(cleaned, _sender(request.scope))
        except (Refused, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=getattr(exc, "status", 400))
        return JSONResponse({"ok": True})

    async def dashboard(request):
        from starlette.responses import HTMLResponse

        from .dashboard import PAGE
        return HTMLResponse(PAGE, headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY",
                                           "Content-Security-Policy": "default-src 'self'; style-src 'unsafe-inline'; "
                                                                      "script-src 'unsafe-inline'"})

    def signup(request, body):
        if body.get("accept_terms") is not True:
            raise ValueError("Read the terms" + (f" at {terms_url}" if terms_url else "") +
                             ' and send {"accept_terms": true} to get a key.')
        return {**store.signup(signup_daily, signups_per_hour),
                "terms": terms_url or None,
                "note": "Shown once; keep it. Searches are kept for the test phase, unlinked from the key."}

    def admin_only():
        caller = _caller.get()
        if not (caller and caller["admin"]):
            raise Refused(403, "Only an admin key can do this.")

    def sent(request, body):
        guard()
        caller = _caller.get()
        if request.method == "POST":
            return submissions.submit(caller["hash"], body)
        return submissions.mine(caller["hash"])

    def one_sent(request, body):
        caller = _caller.get()
        return submissions.one(int(request.path_params["id"]), caller["hash"], caller["admin"])

    def review_list(request, body):
        admin_only()
        return submissions.listing(request.query_params.get("status", "waiting"))

    def review(request, body):
        admin_only()
        return submissions.decide(int(request.path_params["id"]), body)

    async def health(request):
        return JSONResponse({"ok": not problem, **({"problem": problem} if problem else {})})

    def mcp_guard():
        try:
            guard()
        except Refused as exc:
            raise RuntimeError(str(exc)) from None

    hosts = ["127.0.0.1:*", "localhost:*", "[::1]:*", *allowed_hosts]
    mcp = mcp_server.build(router, problem, guard=mcp_guard, record=record, allow_danger=False,
                           servers=find_servers if servers is not None else None,
                           stateless_http=True, json_response=True,
                           transport_security=TransportSecuritySettings(allowed_hosts=hosts))
    mcp_app = mcp.streamable_http_app()

    @contextlib.asynccontextmanager
    async def lifespan(app):
        async with mcp.session_manager.run():
            yield

    reports = store.report_days > 0
    app = Starlette(lifespan=lifespan, routes=[
        Route("/health", health),
        Route("/dashboard", dashboard),
        *([Route("/v1/report", report, methods=["POST"])] if reports else []),
        Route("/v1/search", answer(search), methods=["POST"]),
        *([Route("/v1/mcp/search", answer(mcp_search), methods=["POST"])] if servers is not None else []),
        *([Route("/v1/signup", answer(signup), methods=["POST"])] if signup_daily > 0 else []),
        Route("/v1/skills/{id:int}", answer(skill)),
        Route("/v1/variants", answer(variants)),
        Route("/v1/stats", answer(stats)),
        *([Route("/v1/submissions", answer(sent), methods=["GET", "POST"]),
           Route("/v1/submissions/{id:int}", answer(one_sent)),
           Route("/v1/admin/submissions", answer(review_list)),
           Route("/v1/admin/submissions/{id:int}", answer(review), methods=["POST"])] if submissions else []),
        Mount("/", app=mcp_app),
    ])
    open_paths = ("/health", "/dashboard", *(["/v1/signup"] if signup_daily > 0 else []),
                  *(["/v1/report"] if reports else []))
    return KeyCheck(app, store, open_paths=open_paths)


class OneAtATime:
    """The router behind a lock, except for search: a search only reads what was loaded before
    the service started and takes its own lock around the encoder, so several run together."""

    def __init__(self, router):
        self._router, self._lock = router, threading.Lock()

    def __getattr__(self, name):
        method = getattr(self._router, name)
        if name == "search":
            return method

        def call(*args, **kwargs):
            with self._lock:
                return method(*args, **kwargs)
        return call


class KeyCheck:
    """Reject a request without a known key before it reaches a route. Addresses are not looked
    at: keys are 192 random bits, and limiting requests per address is the reverse proxy's job."""

    def __init__(self, app, store, open_paths=("/health",)):
        self.app, self.store, self.open_paths = app, store, open_paths

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] in self.open_paths:
            return await self.app(scope, receive, send)
        header = dict(scope["headers"]).get(b"authorization", b"").decode("latin-1")
        caller = self.store.key(header[7:].strip()) if header[:7].lower() == "bearer " else None
        if caller is None:
            return await self.refuse(send, 401, "Send a valid key as 'Authorization: Bearer <key>'.")
        token = _caller.set(caller)
        try:
            await self.app(scope, receive, send)
        finally:
            _caller.reset(token)

    @staticmethod
    async def refuse(send, status, message):
        body = json.dumps({"error": message}).encode()
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--index-dir", help="default: ~/.shaula/indices")
    parser.add_argument("--data-dir", required=True, help="where keys and counters are kept")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--allowed-host", action="append", default=[],
                        help="public host name MCP clients will use, e.g. search.example.com (repeatable)")
    parser.add_argument("--add-key", metavar="NAME", help="create a key for NAME, print it once and exit")
    parser.add_argument("--daily", type=int, default=500, help="calls per day for --add-key")
    parser.add_argument("--admin", action="store_true", help="with --add-key: the key may read /v1/stats")
    parser.add_argument("--keep-searches", type=int, default=180, metavar="DAYS",
                        help="test phase: keep each search's wording and results for DAYS days, unlinked from "
                             "keys (default 180; 0 keeps none)")
    parser.add_argument("--keep-reports", type=int, default=180, metavar="DAYS",
                        help="accept usage reports from clients at POST /v1/report and keep them DAYS days "
                             "(default 180; 0 closes it)")
    parser.add_argument("--open-signup", type=int, default=0, metavar="DAILY",
                        help="let anyone get a free key with this daily limit at POST /v1/signup (default 0: off)")
    parser.add_argument("--signups-per-hour", type=int, default=60, help="cap on new free keys per hour")
    parser.add_argument("--terms-url", default="", help="where the service terms are published; shown at sign-up")
    parser.add_argument("--accept-submissions", action="store_true",
                        help="let key holders send their skills for review at /v1/submissions")
    parser.add_argument("--scanner", help="second scanner for sent skills, e.g. the path of Cisco's skill-scanner")
    parser.add_argument("--mcp-index", metavar="DIR",
                        help="an index of MCP servers (benchmark/build_mcp_index.py): opens /v1/mcp/search "
                             "and the search_mcp_servers tool")
    parser.add_argument("--export-searches", metavar="OUT", help="write the kept searches to OUT as JSON lines and exit")
    args = parser.parse_args()
    store = Store(args.data_dir, keep_days=args.keep_searches, report_days=args.keep_reports)
    if args.add_key:
        print(store.add_key(args.add_key, args.daily, args.admin))
        return
    if args.export_searches:
        with open(args.export_searches, "w", encoding="utf8") as out:
            for search in store.export_searches():
                out.write(json.dumps(search, ensure_ascii=False) + "\n")
        return
    import uvicorn

    from . import mcp_server
    from .cwd_guard import elsewhere
    index, nobody = Path(args.index_dir).resolve() if args.index_dir else None, Path(args.data_dir).resolve() / "no-user-skills"
    router = SkillRouter(index_dir=index, user_dir=nobody)
    with elsewhere():
        problem, servers = mcp_server.preload(router), None
    if args.mcp_index and not problem:   # one copy of the model serves both indexes
        servers = SkillRouter(index_dir=Path(args.mcp_index).resolve(), user_dir=nobody, shared_model=router._model)
        failed = mcp_server.preload(servers)
        if failed:
            print(f"Not serving MCP servers: {failed}", file=sys.stderr)
            servers = None
    sent = None
    if args.accept_submissions:
        from . import refresh, submissions
        try:
            refresh._SCANNER = refresh.usable_scanner(args.scanner) if args.scanner else None
        except ValueError as exc:
            sys.exit(str(exc))
        sent = submissions.Submissions(args.data_dir)
    uvicorn.run(build_app(router, store, problem, args.allowed_host, args.open_signup,
                          args.signups_per_hour, args.terms_url, sent, servers),
                host=args.host, port=args.port, log_level="warning", access_log=False)


if __name__ == "__main__":
    main()
