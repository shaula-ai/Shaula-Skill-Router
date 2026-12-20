"""Skills sent in by their authors for the hosted index: read and scanned on the server, then
decided by a person, then added by the next update round.

    POST /v1/submissions            {"repo": "owner/name" or a github.com link, "path": "skills/x", "note": "..."}
    GET  /v1/submissions            the caller's own submissions
    GET  /v1/submissions/{id}       one of them (admin keys: any)
    GET  /v1/admin/submissions      ?status=waiting (default) | queued | approved | rejected | failed | added
    POST /v1/admin/submissions/{id} {"decision": "approve" | "reject", "tier": "no_finding" | "caution", "note": "..."}

A submission goes queued -> (read and scanned in the background) -> waiting -> approved or
rejected -> added. Reading means fetching the repository at its current commit without running
anything, then the rule scan of each skill folder and, when the server has one, the second
scanner (see refresh.second_scan). Nothing is listed until a person approves it, and it is listed
at the commit that person looked at: if the author changes the skill afterwards, the update round
lists the new version with its own scan, not with the approval.

Kept in DATA_DIR/submissions.sqlite: the repository, the folder, the note, what was read and
scanned, the decision, and a hash of the key that sent it (so its sender can see how it went).
"""
import json
import re
import sqlite3
import threading
import time
from pathlib import Path

from . import refresh

DB_NAME = "submissions.sqlite"
STATUSES = ("queued", "waiting", "approved", "rejected", "failed", "added")
TIERS = ("no_finding", "caution")
PER_KEY_DAILY = 5
MOST_SKILLS = 30
_REPO = re.compile(r"(?:https?://github\.com/)?([A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))/([A-Za-z0-9._-]{1,100}?)"
                   r"(?:\.git)?(?:/tree/[^/]+(?:/(.*))?)?/?")
_PATH = re.compile(r"[A-Za-z0-9._ @+-]+(?:/[A-Za-z0-9._ @+-]+)*")


class Refused(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def parse(body):
    """(repo, path, note) from a submission body, or ValueError."""
    if not isinstance(body.get("repo"), str):
        raise ValueError('repo is required: "owner/name" or a github.com link.')
    found = _REPO.fullmatch(body["repo"].strip())
    if not found:
        raise ValueError('repo must be "owner/name" or a github.com link to a public repository.')
    owner, name, linked = found.groups()
    path = body.get("path", linked) or ""
    if not isinstance(path, str):
        raise ValueError("path must be text.")
    path = path.strip().strip("/")
    if path.endswith("SKILL.md"):
        path = path[:-len("SKILL.md")].rstrip("/")
    if path and (not _PATH.fullmatch(path) or ".." in path.split("/")):
        raise ValueError("path must be a folder inside the repository, such as skills/my-skill.")
    note = body.get("note") or ""
    if not isinstance(note, str) or len(note) > 1000:
        raise ValueError("note must be text of at most 1000 characters.")
    return f"{owner}/{name}", path, note.strip()


class Submissions:
    """The queue, the background reader and the decisions, in one SQLite file."""

    def __init__(self, data_dir, read=None, per_key_daily=PER_KEY_DAILY, start=True):
        Path(data_dir).mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(Path(data_dir) / DB_NAME, check_same_thread=False, timeout=30)
        self._db.executescript("""
            CREATE TABLE IF NOT EXISTS submissions (
                id INTEGER PRIMARY KEY AUTOINCREMENT, sender TEXT, repo TEXT, path TEXT, note TEXT,
                status TEXT, sent TEXT, read_at TEXT, commit_ TEXT, skills TEXT, problem TEXT,
                decided TEXT, tier TEXT, decision_note TEXT, added TEXT);
            CREATE INDEX IF NOT EXISTS submissions_status ON submissions (status);
            CREATE INDEX IF NOT EXISTS submissions_sender ON submissions (sender);
        """)
        self._read = read or read_repository
        self.per_key_daily = per_key_daily
        self._wake = threading.Event()
        if start:
            threading.Thread(target=self._work, name="shaula-submissions", daemon=True).start()

    # -- sending and looking ------------------------------------------------------------------
    def submit(self, sender, body):
        repo, path, note = parse(body)
        today = time.strftime("%Y-%m-%d", time.gmtime())
        with self._lock, self._db:
            sent = self._db.execute("SELECT COUNT(*) FROM submissions WHERE sender = ? AND sent LIKE ?",
                                    (sender, today + "%")).fetchone()[0]
            same = self._db.execute("SELECT id FROM submissions WHERE repo = ? AND path = ? AND status IN "
                                    "('queued', 'waiting')", (repo, path)).fetchone()
            if same:
                row = same[0]
            elif sent >= self.per_key_daily:
                raise Refused(429, f"A key can send {self.per_key_daily} skills a day; try again tomorrow.")
            else:
                row = self._db.execute("INSERT INTO submissions (sender, repo, path, note, status, sent) "
                                       "VALUES (?, ?, ?, ?, 'queued', ?)",
                                       (sender, repo, path, note, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
                                       ).lastrowid
        self._wake.set()
        return self._public(self._row(row))

    def mine(self, sender):
        with self._lock:
            ids = [r[0] for r in self._db.execute("SELECT id FROM submissions WHERE sender = ? ORDER BY id DESC "
                                                  "LIMIT 100", (sender,))]
        return [self._public(self._row(i)) for i in ids]

    def one(self, number, sender, admin=False):
        row = self._row(number)
        if row is None or not (admin or row["sender"] == sender):
            raise Refused(404, "No such submission for this key.")
        return self._full(row) if admin else self._public(row)

    def listing(self, status="waiting"):
        if status not in STATUSES:
            raise ValueError(f"status is one of {', '.join(STATUSES)}.")
        with self._lock:
            ids = [r[0] for r in self._db.execute("SELECT id FROM submissions WHERE status = ? ORDER BY id LIMIT 500",
                                                  (status,))]
        return [self._full(self._row(i)) for i in ids]

    # -- deciding --------------------------------------------------------------------------------
    def decide(self, number, body):
        decision, tier, note = body.get("decision"), body.get("tier", "no_finding"), body.get("note") or ""
        if decision not in ("approve", "reject"):
            raise ValueError('decision is "approve" or "reject".')
        if decision == "approve" and tier not in TIERS:
            raise ValueError(f"tier is one of {', '.join(TIERS)}: what the person who read the skill found.")
        if not isinstance(note, str) or len(note) > 2000:
            raise ValueError("note must be text of at most 2000 characters.")
        row = self._row(number)
        if row is None:
            raise Refused(404, "No such submission.")
        if row["status"] != "waiting":
            raise Refused(409, f"Only a waiting submission can be decided; this one is {row['status']}.")
        if decision == "approve" and not note.strip():
            raise ValueError("Say in note what was read and why it is safe enough to list.")
        with self._lock, self._db:
            self._db.execute("UPDATE submissions SET status = ?, decided = ?, tier = ?, decision_note = ? WHERE id = ?",
                             ("approved" if decision == "approve" else "rejected", time.strftime("%Y-%m-%d"),
                              tier if decision == "approve" else None, note.strip(), number))
        return self._full(self._row(number))

    def approved(self):
        """What the update round adds: the approved submissions with what was read."""
        return self.listing("approved")

    def mark_added(self, number, how="added"):
        with self._lock, self._db:
            self._db.execute("UPDATE submissions SET status = 'added', added = ? WHERE id = ?",
                             (f"{time.strftime('%Y-%m-%d')} {how}", number))

    # -- reading in the background --------------------------------------------------------------
    def work_once(self):
        """Read and scan the oldest queued submission; False when none is queued."""
        with self._lock:
            row = self._db.execute("SELECT id, repo, path FROM submissions WHERE status = 'queued' ORDER BY id "
                                   "LIMIT 1").fetchone()
        if row is None:
            return False
        number, repo, path = row
        try:
            commit, skills = self._read(repo, path)
            status, problem = ("waiting", None) if skills else ("failed", "No SKILL.md was found there.")
        except Exception as exc:     # a broken repository must not stop the queue
            commit, skills, status, problem = None, [], "failed", str(exc)[-300:]
        with self._lock, self._db:
            self._db.execute("UPDATE submissions SET status = ?, read_at = ?, commit_ = ?, skills = ?, problem = ? "
                             "WHERE id = ?", (status, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), commit,
                                              json.dumps(skills, ensure_ascii=False), problem, number))
        return True

    def _work(self):
        while True:
            try:
                while self.work_once():
                    pass
            except Exception:       # keep the reader alive; the submission stays queued
                time.sleep(30)
            self._wake.wait(300)
            self._wake.clear()

    # -- rows ----------------------------------------------------------------------------------------
    def _row(self, number):
        with self._lock:
            cursor = self._db.execute("SELECT * FROM submissions WHERE id = ?", (number,))
            names = [d[0] for d in cursor.description]
            found = cursor.fetchone()
        if found is None:
            return None
        row = dict(zip(names, found))
        row["commit"] = row.pop("commit_")
        row["skills"] = json.loads(row["skills"] or "[]")
        return row

    @staticmethod
    def _public(row):
        """What the sender sees: how it went and the scan, without the reviewer's working notes."""
        return {"id": row["id"], "repo": row["repo"], "path": row["path"], "status": row["status"],
                "sent": row["sent"], "commit": row["commit"], "problem": row["problem"],
                "skills": [{key: s.get(key) for key in ("path", "name", "level", "why")} for s in row["skills"]],
                **({"decision_note": row["decision_note"]} if row["status"] in ("rejected", "approved", "added") else {})}

    @staticmethod
    def _full(row):
        full = {key: value for key, value in row.items() if key != "sender"}
        if row["commit"]:
            for skill in full["skills"]:
                folder = skill["path"].rpartition("/")[0]
                skill["browse"] = f"https://github.com/{row['repo']}/tree/{row['commit']}/{folder}".rstrip("/")
        return full


def read_repository(repo, path):
    """(commit, [record]) for the skills of a public repository, or of one folder in it: fetched without
    running anything, each folder rule-scanned and, when refresh has a second scanner, scanned by it too."""
    state, value = refresh.head(repo)
    if state != "ok":
        raise ValueError(f"{repo} could not be read ({state}: {value}). Is it public?")
    found = refresh.inspect(repo, None, (), (), value, only=path or None, most=MOST_SKILLS)
    return found["commit"], found["new"]


def add_approved(submissions, work, index_meta, log=print):
    """Before an update round's apply: write each approved submission whose repository the index does
    not hold into WORK/repos.jsonl as a found repository with only its approved skills. Returns
    {(repo, path): (submission id, tier, note, commit)} for after_apply."""
    held = {m["source"]["repo"] for m in index_meta}
    approved, lines = {}, []
    for sub in submissions.approved():
        for skill in sub["skills"]:
            approved[(sub["repo"], skill["path"])] = (sub["id"], sub["tier"], sub["decision_note"], sub["commit"])
        if sub["repo"] not in held and sub["skills"]:
            lines.append({"repo": sub["repo"], "state": "found", "commit": sub["commit"], "previous": None,
                          "history": True, "new": sub["skills"], "changed": [], "removed": [], "unread": []})
    if lines:
        work.mkdir(parents=True, exist_ok=True)
        with open(work / refresh.RESULTS, "a", encoding="utf8") as file:
            for line in lines:
                file.write(json.dumps(line, ensure_ascii=False) + "\n")
        log(f"{len(lines)} approved submissions from repositories the index does not hold are added")
    return approved


def after_apply(out, approved, today=None):
    """After apply: give each approved skill in the new index the reviewer's tier, if it is listed at the
    commit the reviewer read. Returns (how many skills got it, {submission id: how it was added}); the
    caller marks them added with mark_added once the new index is in use."""
    if not approved:
        return 0, {}
    path = out / "cli_meta.json"
    meta = json.loads(path.read_text(encoding="utf8"))
    given, seen = 0, {}
    for m in meta:
        key = (m["source"]["repo"], m["source"]["path"])
        if key not in approved:
            continue
        number, tier, note, commit = approved[key]
        if commit and commit in m["source"].get("raw_url", ""):
            m["safety"] = {**(m.get("safety") or {}), "tier": tier, "basis": "reviewed", "commit": commit,
                           "reviewed": today or time.strftime("%Y-%m-%d"), "why": f"Sent by its author, read by a person: {note}"[:300]}
            given += 1
            seen.setdefault(number, "added")
        else:
            seen[number] = "added at a newer commit, with its own scan"
    path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf8")
    return given, seen
