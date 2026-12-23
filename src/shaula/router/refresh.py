"""Bring an index up to date with the repositories its skills came from.

    shaula-refresh check INDEX WORK [--repo OWNER/REPO ...] [--limit N] [--workers 4] [--new-since DATE]
    shaula-refresh apply INDEX WORK OUT [--allow-drop 0.02] [--no-new]
    shaula-refresh round INDEX WORK OUT [the options of both]      # check, then apply
    check and round also take --scanner PATH: a second scanner run on each whole skill folder read

check asks each repository of the index for its current commit (git ls-remote: no account and
no API quota). For one that moved it fetches the two commits without file contents, lists what
changed between them, and reads only the skills that are new or changed; each is rule-scanned
as text. Nothing fetched is run, and no stored credential is used. One line per repository goes
to WORK/repos.jsonl: an interrupted run continues where it stopped, and a repository that
failed is asked again. --new-since also looks on GitHub for repositories created since a date.
GitHub rations fetches by visitors without an account, and refuses them the way it refuses for
a deleted repository. So check first asks every repository for its commit in a way that is not
rationed, looks a refusal up in the public API before the repository counts as gone, and then
reads the ones that moved, waiting and asking again whenever a fetch is refused.

apply writes a new index folder OUT from INDEX and WORK; INDEX is not changed.
  - A skill whose repository is gone, or that was deleted from it, is dropped.
  - A skill only a rule scan had read moves to the new commit with the new scan.
  - A skill a model reviewed, or one held back as danger or malicious, keeps the commit that
    was reviewed: a rule scan does not replace a review, and a scan of the SKILL.md alone does
    not replace a scan of the whole folder. Its safety entry gains "newer", the commit that is
    waiting for a review, and it is listed in WORK/needs_review.jsonl.
  - A new skill is added with its rule scan, unless its description is too thin to match or it
    is a copy of a listed skill of the same name; those go to the unlisted file. --no-new adds
    none: for a curated subset that should not grow by itself.
With --scanner (Cisco's skill-scanner, `pip install cisco-ai-skill-scanner`, or SHAULA_SECOND_SCANNER),
every skill folder read whole is also scanned by it (static and behavioural analysis, no model, no
API key passed on). A HIGH or CRITICAL finding on a skill the rule scan found nothing in makes it
`caution`, marked as automated and not confirmed, and lists it in WORK/needs_review.jsonl; it never
hides a skill, and it never replaces a review.
OUT/refreshed.json records the commit each repository was read at, so the next check, run on
OUT with a new WORK folder, compares against it.
"""
import argparse
import contextlib
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from pathlib import Path

from . import cwd_guard, remote, safety, unlisted, user_skills
from .description_rank import passage, vector_path

MAX_FILES = 2000     # files of one skill folder that are read; a larger folder has only its SKILL.md read
MAX_FOLDERS = 200    # skill folders of one repository fetched whole in one run; beyond it, SKILL.md only
MAX_BYTES = 2_000_000
RESULTS = "repos.jsonl"
STATE = "refreshed.json"
# How far a check went. A check is replaced only by one that went at least as far.
DEPTH = {"not-scanned": 0, "rule-scan-md": 1, "rule-scan": 2, "findings-read": 3, "screened": 3,
         "reviewed-in-part": 3, "reviewed": 3}
HELD = {"danger", "malicious"}
RAW = "https://raw.githubusercontent.com/{}/{}/{}"
_SCANNER = None      # path of the second scanner; set by check() in this process and in its workers
SCANNER_NAME = "cisco-skill-scanner"
_COMMIT = re.compile(r"https://raw\.githubusercontent\.com/[^/]+/[^/]+/([0-9a-f]{40}(?:[0-9a-f]{24})?)/")
# What git says when it is not let in. Without an account a deleted or private repository asks
# for a login, and so does GitHub when it is rate-limiting the visitor. A network failure is not in this list.
_REFUSED = re.compile(r"not found|could not read Username|DMCA|has been disabled", re.I)
_FRONT = re.compile(r"\A" + chr(0xFEFF) + r"?\s*---\s*\n.*?\n---\s*(?:\n|\Z)", re.S)
_NOT_PROSE = ("#", "---", "<!--", "```", "|", "![")
QUERIES = ("topic:agent-skills", "topic:claude-skills", "topic:claude-code-skills", "topic:skills topic:claude-code",
           "topic:agentskills", "topic:skill-md", "topic:codex-skills")
SEARCH = "https://api.github.com/search/repositories"
API = "https://api.github.com/repos/{}"
WAITS = (60, 120, 240, 480, 900)    # seconds between tries while GitHub refuses anonymous requests
CATEGORIES = [(name, re.compile(pattern, re.I)) for name, pattern in (
    ("security", r"secur|vulnerab|pentest|owasp|threat|malware|audit"),
    ("testing", r"\btest|qa\b|playwright|pytest|jest|e2e"),
    ("database", r"sql|postgres|database|mongo|redis|supabase|prisma|schema"),
    ("devops", r"docker|kubernetes|k8s|deploy|ci/cd|terraform|aws|azure|gcp|cloud|infra|monitor"),
    ("frontend", r"react|next\.?js|vue|svelte|css|tailwind|frontend|front-end|ui component|html"),
    ("design", r"design|figma|ux\b|typograph|brand|logo"),
    ("mobile", r"ios|android|swift|kotlin|react native|flutter|mobile"),
    ("ai-ml", r"\bllm|prompt|machine learning|model training|fine-tun|rag\b|embedding|agent sdk|mcp"),
    ("data", r"csv|excel|spreadsheet|pandas|data analy|dataset|etl|visualiz|chart|dashboard"),
    ("research", r"paper|literature|academic|citation|research|scientific|arxiv"),
    ("docs-writing", r"document|readme|writing|copywrit|blog|article|pdf|docx|markdown|translate"),
    ("marketing", r"seo|marketing|social media|campaign|ads\b|newsletter|growth"),
    ("finance", r"financ|accounting|invoice|trading|stock|crypto|tax\b|budget"),
    ("media", r"video|audio|image|music|podcast|ffmpeg|animation|3d"),
    ("git-workflow", r"\bgit\b|commit|pull request|code review|changelog|release"),
    ("backend", r"api\b|backend|server|rest\b|graphql|microservice|python|rust|golang|java\b|typescript"),
    ("productivity", r"calendar|email|notion|slack|meeting|task|todo|planning|project manage"))]


def category(text):
    return next((name for name, pattern in CATEGORIES if pattern.search(text)), "other")


def _say(text):
    print(text, flush=True)


_NO_LOGIN = ["-c", "credential.helper="]


def _run(args, cwd=None, timeout=180, data=None):
    """(exit code, stdout bytes, stderr text) of one git command. credential.helper is emptied:
    a repository that turned private must read as gone, not open with the account of whoever runs this."""
    return remote.run([*_NO_LOGIN, *args], cwd, timeout, data, GCM_INTERACTIVE="never")


def head(repo):
    """("ok", commit), ("gone", why), ("refused", why) or ("error", why) for the commit a repository's
    HEAD names now. Refused is not gone: GitHub answers a visitor it is rate-limiting the way it
    answers for a deleted repository, so confirm() is asked before anything is dropped.
    It asks in git's first protocol, where the list of refs is one plain request: GitHub rations
    the requests that fetch, and this is not one of them."""
    code, out, err = _run(["-c", "protocol.version=0", "ls-remote", remote._ORIGIN.format(repo), "HEAD"], timeout=60)
    if code == 0:
        commit = out.decode("utf8", "replace").split("\t")[0].strip()
        if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit):       # sha1 or sha256 object names
            return "ok", commit
        return ("gone", "the repository is empty") if not out.strip() else ("error", "HEAD names no commit")
    return ("refused" if _REFUSED.search(err) else "error"), " ".join(err.split())[-200:]


class Limited(ValueError):
    """GitHub refused a fetch from a repository it had just listed: it is rationing this visitor."""


def let_in(repo):
    """Whether GitHub answers a fetch-type request for this repository now."""
    return _run(["-c", "protocol.version=2", "ls-remote", remote._ORIGIN.format(repo), "HEAD"], timeout=60)[0] == 0


def confirm(repo, urlopen=urllib.request.urlopen):
    """What GitHub's public API says of a repository git could not read: "gone", "there" or "unknown".
    Sixty such questions an hour are answered without an account; past that the answer is "unknown"."""
    try:
        with urlopen(urllib.request.Request(API.format(repo), headers={"Accept": "application/vnd.github+json"}),
                     timeout=30):
            return "there"
    except urllib.error.HTTPError as exc:
        return "gone" if exc.code in (404, 410, 451) else "unknown"
    except OSError:
        return "unknown"


def classify(indexed, known, files, diff):
    """(new, changed, removed) SKILL.md paths of one repository.

    indexed: paths the index lists. known: paths left out of it (thin, or a copy). files: every
    file at the new commit. diff: {path: status} from the indexed commit to the new one, or None
    when the indexed commit can no longer be fetched; then every listed skill counts as changed.
    A skill is changed when any file of its folder is, not only its SKILL.md."""
    present = {f for f in files if f == "SKILL.md" or f.endswith("/SKILL.md")}
    indexed, known = set(indexed), set(known)
    removed = sorted(indexed - present)
    if diff is None:
        return sorted(present - indexed - known), sorted(indexed & present), removed
    touched = {""} if any("/" not in p or p.split("/", 1)[0] in remote._ROOT_PARTS for p in diff) else set()
    for path in diff:
        parts = path.split("/")[:-1]
        touched.update("/".join(parts[:n]) for n in range(1, len(parts) + 1))
    changed = sorted(p for p in indexed & present if p.rpartition("/")[0] in touched)
    # A left-out skill whose SKILL.md was rewritten is weighed again: it may no longer be thin.
    new = sorted(p for p in present - indexed if diff.get(p) == "A" or (diff.get(p) == "M" and p in known))
    return new, changed, removed


def describe(text, path, repo):
    """(name, description) of a SKILL.md: its front matter, else its folder name and first line of prose."""
    try:
        found = user_skills.front_matter(text.lstrip())
    except ValueError:
        found = {}
    folder = path.rpartition("/")[0]
    name = (found.get("name") or folder.rpartition("/")[2] or repo.rpartition("/")[2]).strip()[:200]
    description = (found.get("description") or "").strip()
    if not description:
        lines = (line.strip() for line in _FRONT.sub("", text, count=1).splitlines())
        description = next((line[:1000] for line in lines if line and not line.startswith(_NOT_PROSE)), "")
    return name, description[:4000]


def _scanner_command(scanner):
    command = [str(part) for part in scanner] if isinstance(scanner, (list, tuple)) else [str(scanner)]
    if os.name == "nt" and command[0].lower().endswith((".cmd", ".bat")):
        raise ValueError(f"{command[0]} cannot be the second scanner: for a .cmd or .bat file Windows would read the "
                         "name of a skill's folder, which a stranger chose, as commands. Name the program it starts.")
    # Windows starts a program by a relative path only when it is written with backslashes.
    start = os.path.abspath(command[0]) if os.path.dirname(command[0]) else cwd_guard.program(command[0])
    return [start, *command[1:]]


def usable_scanner(scanner):
    """The scanner, once it has been started: one that cannot start would leave every skill looking
    as if it had found nothing."""
    try:
        subprocess.run([*_scanner_command(scanner), "--version"], capture_output=True, stdin=subprocess.DEVNULL, timeout=120)
    except subprocess.TimeoutExpired:
        pass
    except OSError as exc:
        raise ValueError(f"The second scanner cannot be started: {scanner} ({exc})") from None
    return scanner


def second_scan(folder, scanner=None, timeout=300):
    """The second scanner's verdict on one skill folder: {"name", "max", "high": [rule ids]} or {"name", "error"}.
    The folder is only read. No API key reaches the scanner, so it cannot call a model."""
    scanner = scanner or _SCANNER
    if not scanner:
        return None
    env = {k: v for k, v in os.environ.items() if not k.upper().endswith(("_API_KEY", "_TOKEN", "_KEY", "_SECRET"))}
    env["PYTHONUTF8"] = "1"
    try:
        done = subprocess.run([*_scanner_command(scanner), "scan", str(folder), "--use-behavioral", "--format", "json"],
                              capture_output=True, timeout=timeout, env=env)
        text = done.stdout.decode("utf8", "replace")
        found = json.loads(text[text.index("{"):])
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        return {"name": SCANNER_NAME, "error": str(exc)[:200]}
    high = sorted({f["rule_id"] for f in found.get("findings", []) if f.get("severity") in ("HIGH", "CRITICAL")})
    return {"name": SCANNER_NAME, "max": found.get("max_severity"), "high": high}


def _record(path, raw, findings, basis, repo):
    name, description = describe(raw.decode("utf8", "replace"), path, repo)
    record = {"path": path, "name": name, "description": description, "sha256": hashlib.sha256(raw).hexdigest(),
              "level": safety.level_of(findings), "basis": basis}
    if findings:
        ordered = sorted(findings, key=lambda f: safety._ORDER[f["severity"]])
        record["why"] = "; ".join(dict.fromkeys(f["why"] for f in ordered))[:300]
    return record


def inspect(repo, old=None, indexed=(), known=(), tip=None, only=None, most=None):
    """What changed for one repository's skills since commit `old` (None: everything is new).
    `tip`, the commit head() gave, tells which object names the repository uses.

    Returns {"commit", "previous", "history", "new": [record], "changed": [record], "removed":
    [path], "unread": [path]}. A record holds path, name, description, the SKILL.md's sha256 and
    its rule scan: level, basis (rule-scan when the whole folder was read, rule-scan-md when
    only the SKILL.md was) and why. only: a skill folder; the skills outside it are not read.
    most: refuse (ValueError) a repository with more skills to read than that."""
    with tempfile.TemporaryDirectory(prefix="shaula-refresh-", ignore_cleanup_errors=True) as temp:
        commit = remote.Commit(repo, os.path.join(temp, "git"), options=_NO_LOGIN, seconds=3600, sha256=bool(tip) and len(tip) == 64,
                               failed=lambda err: Limited if _REFUSED.search(err) else ValueError)
        result = {"commit": commit.id, "previous": old, "history": True, "new": [], "changed": [], "removed": [],
                  "unread": []}
        if commit.id == old:
            return result
        commit.list()
        # A folder with a name that cannot be read right is not read at all.
        spoiled = {""} if commit.refused else set()
        spoiled |= {path[:at] for path in commit.refused[:1000] for at, ch in enumerate(path) if ch == "/"}
        if len(commit.refused) > 1000:
            raise ValueError(f"{repo} holds {len(commit.refused)} file names git refuses")
        closed = {path for path in commit.paths if path.endswith("/SKILL.md") and path.rpartition("/")[0] in spoiled}
        result["unread"] += sorted(closed.union(path for path in commit.refused if path.endswith("/SKILL.md")))
        diff = None
        if old:
            try:
                commit.fetch(old)
                names = commit.git("diff", "--name-status", "--no-renames", "-z", old, commit.id).decode("utf8", "backslashreplace").split("\0")
                diff = dict(zip(names[1::2], names[0::2]))
                diff.update({link: "M" for link in commit.through_links(list(diff)) if link not in diff})
            except Limited:
                raise
            except ValueError:      # history was rewritten: the indexed commit is no longer there
                result["history"] = False
        added, changed, result["removed"] = classify(indexed, known, commit.paths, diff)
        wanted = [path for path in added + changed if path not in closed]
        if only is not None:
            folder = only.strip("/")
            wanted = [p for p in wanted if p.rpartition("/")[0] == folder or p.startswith(folder + "/") or not folder]
        if most is not None and len(wanted) > most:
            raise ValueError(f"{repo} holds {len(wanted)} skills; send one skill folder at a time")
        whole = {}
        if len(wanted) <= MAX_FOLDERS:
            roots = {p: p.rpartition("/")[0] for p in wanted if "/" in p}
            whole = {p: commit.files(root) for p, root in roots.items() if len(commit.below(root)) <= MAX_FILES}
        places = [commit.leads_to(p) for p in wanted]        # a SKILL.md may be a link to another
        commit.get([*places, *(place for files in whole.values() for _, place, _ in files)])
        with contextlib.closing(commit.read(places, MAX_BYTES)) as texts:
            # The second scanner may take hours for all of them: git is not kept waiting for it.
            for n, (path, raw) in enumerate(zip(wanted, list(texts) if whole else texts)):
                if raw is None or len(raw) > MAX_BYTES:
                    result["unread"].append(path)
                    continue
                second = None
                if path in whole:
                    findings, basis = commit.scan(whole[path])["findings"], "rule-scan"
                    if _SCANNER:
                        folder = Path(temp, f"skill-{n}")
                        folder.mkdir()
                        left = commit.write(whole[path], folder)
                        second = {**second_scan(folder), **({"left_out": left} if left else {})}
                else:
                    findings, basis = safety.scan_bytes(raw)[0], "rule-scan-md"
                record = _record(path, raw, findings, basis, repo)
                if second:
                    record["scanner"] = second
                result["changed" if path in changed else "new"].append(record)
        return result


def discover(since, urlopen=urllib.request.urlopen, pause=7, pages=3, log=_say):
    """Repositories created since a date and tagged as holding agent skills: [{"repo", "stars", "license"}].
    GitHub's public search, without an account, allows ten requests a minute: it waits between them.
    The reply is someone else's text: only a repository name, a number and a licence id are kept."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", since):
        raise ValueError("The date is written YYYY-MM-DD")
    found = {}
    for query in QUERIES:
        for page in range(1, pages + 1):
            url = SEARCH + "?" + urllib.parse.urlencode({"q": f"{query} created:>={since}", "sort": "stars",
                                                         "order": "desc", "per_page": 100, "page": page})
            try:
                request = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json"})
                with urlopen(request, timeout=30) as reply:
                    items = json.load(reply).get("items") or []
            except (OSError, ValueError, AttributeError) as exc:
                log(f"search stopped at {query!r} page {page}: {exc}")
                break
            for item in items:
                name = item.get("full_name") if isinstance(item, dict) else None
                if not isinstance(name, str) or not remote._REPO.fullmatch(name) or item.get("fork") or item.get("archived"):
                    continue
                licence = (item.get("license") or {}).get("spdx_id") if isinstance(item.get("license"), dict) else None
                entry = {"repo": name}
                if type(item.get("stargazers_count")) is int:
                    entry["stars"] = item["stargazers_count"]
                if isinstance(licence, str) and re.fullmatch(r"[\w.+-]{1,40}", licence):
                    entry["license"] = licence
                found.setdefault(name.casefold(), entry)
            time.sleep(pause)
            if len(items) < 100:
                break
    return list(found.values())


def _commit_of(meta):
    match = _COMMIT.match((meta.get("source") or {}).get("raw_url") or "")
    return (meta.get("safety") or {}).get("commit") or (match and match[1])


def _checked(index):
    """{repo: the commit it was last read at} from an earlier refresh; {} for an index never refreshed."""
    path = Path(index) / STATE
    return json.loads(path.read_text(encoding="utf8"))["checked"] if path.exists() else {}


def _repositories(meta, checked=()):
    """{repo: {"commit", "paths"}} of the skills an index lists. The commit is the one the repository
    was last read at, else the one most of its skills name."""
    found = {}
    for m in meta:
        source = m.get("source") or {}
        if source.get("repo") and source.get("path") and remote._REPO.fullmatch(source["repo"]):
            entry = found.setdefault(source["repo"], {"commits": Counter(), "paths": set()})
            entry["paths"].add(source["path"])
            entry["commits"][_commit_of(m)] += 1
    checked = dict(checked)
    return {repo: {"commit": checked.get(repo) or entry["commits"].most_common(1)[0][0], "paths": entry["paths"]}
            for repo, entry in found.items()}


def _left_out(index):
    """[(metadata, reason, listed row)] of the unlisted file, [] without one."""
    path = Path(index) / unlisted.FILE_NAME
    if not path.exists():
        return []
    db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        return [(json.loads(meta), reason, listed)
                for meta, reason, listed in db.execute("SELECT meta,reason,listed FROM unlisted ORDER BY rowid")]
    finally:
        db.close()


def results(work):
    """{repo: its latest line in WORK/repos.jsonl}."""
    path, found = Path(work) / RESULTS, {}
    if path.exists():
        for line in path.read_text(encoding="utf8").splitlines():
            if line.strip():
                item = json.loads(line)
                found[item["repo"]] = item
    return found


def _configure(origin, git, scanner=None):
    global _SCANNER
    remote._ORIGIN, remote._GIT, _SCANNER = origin, git, scanner


def _one(repo, entry, known, about):
    """One repository's line for WORK/repos.jsonl. entry: its commit and listed paths, None for a new one."""
    try:
        state, value = head(repo)
        if state != "ok":
            return {"repo": repo, "state": state, "why": value}
        if entry and value == entry["commit"]:
            return {"repo": repo, "state": "same", "commit": value}
        try:
            found = inspect(repo, entry and entry["commit"], entry["paths"] if entry else (), known, value)
        except Limited as exc:      # the repository is there: it was just listed
            return {"repo": repo, "state": "limited", "why": str(exc)[-300:]}
        kept = {key: about[key] for key in ("stars", "license") if key in (about or ())}
        return {"repo": repo, "state": "moved" if entry else "found", **kept, **found}
    except Exception as exc:     # one repository must not stop the run; it is asked again next time
        return {"repo": repo, "state": "error", "why": str(exc)[-300:]}


def check(index, work, repos=None, limit=None, workers=4, new_since=None, max_new=200, log=_say,
          confirm=confirm, sleep=time.sleep, scanner=None):
    """Ask the repositories of an index what changed; append one line each to WORK/repos.jsonl.
    scanner: path of a second scanner for whole skill folders (see second_scan)."""
    global _SCANNER
    scanner = scanner or os.environ.get("SHAULA_SECOND_SCANNER") or None
    if scanner:
        usable_scanner(scanner)
    previous, _SCANNER = _SCANNER, scanner
    index, work = Path(index), Path(work)
    work.mkdir(parents=True, exist_ok=True)
    listed = _repositories(json.loads((index / "cli_meta.json").read_text(encoding="utf8")), _checked(index))
    known = {}
    for meta, _, _ in _left_out(index):
        source = meta.get("source") or {}
        if source.get("repo") and source.get("path"):
            known.setdefault(source["repo"], set()).add(source["path"])
    extra = {}
    if new_since:
        have = {repo.casefold() for repo in listed}
        fresh = [r for r in discover(new_since, log=log) if r["repo"].casefold() not in have]
        log(f"{len(fresh)} repositories created since {new_since} are not in the index; reading up to {max_new}")
        extra = {r["repo"]: r for r in fresh[:max_new]}
    done = {repo for repo, r in results(work).items() if r["state"] != "error"}
    todo = [repo for repo in (repos or [*sorted(listed), *extra]) if repo not in done][:limit]

    states, asked, moved, tries, pool = Counter(), 0, [], Counter(), None
    out = open(work / RESULTS, "a", encoding="utf8")
    try:

        def write(result):
            nonlocal asked
            out.write(json.dumps(result, ensure_ascii=False) + "\n")
            out.flush()
            states[result["state"]] += 1
            asked += 1
            if asked % 500 == 0:
                log(f"{asked}/{len(todo)} {dict(states)}")

        # 1. Which repositories moved: one small request each, of the kind GitHub does not ration.
        with ThreadPoolExecutor(max(workers, 1) * 4) as threads:
            for repo, (state, value) in zip(todo, threads.map(head, todo)):
                entry = listed.get(repo)
                if state == "refused":      # deleted, private, or rationed after all: the public API tells which
                    state = {"gone": "gone", "there": "ok"}.get(confirm(repo), "error")
                if state == "ok" and entry and value == entry["commit"]:
                    write({"repo": repo, "state": "same", "commit": value})
                elif state == "ok":
                    moved.append(repo)
                else:
                    write({"repo": repo, "state": state, "why": value})
        log(f"{len(moved)} of {len(todo)} repositories moved or are new; reading them")

        # 2. Read the ones that moved. Processes, not threads: the rule scan is the slow part and it is all Python.
        job = lambda repo: (repo, listed.get(repo), sorted(known.get(repo, ())), extra.get(repo))
        if workers > 1:
            pool = ProcessPoolExecutor(workers, initializer=_configure,
                                       initargs=(remote._ORIGIN, remote._GIT, scanner))
        queue = moved
        while queue:
            batch, queue = queue[:max(workers, 1) * 5], queue[max(workers, 1) * 5:]
            if pool is None:
                found = [_one(*job(repo)) for repo in batch]
            else:
                jobs = {pool.submit(_one, *job(repo)): repo for repo in batch}
                found = []
                for finished in as_completed(jobs):
                    try:
                        found.append(finished.result())
                    except Exception as exc:     # a worker died; the repository is asked again next time
                        found.append({"repo": jobs[finished], "state": "error", "why": str(exc)[-300:]})
            again = []
            for result in found:
                if result["state"] == "refused":
                    result["state"] = {"gone": "gone", "there": "limited"}.get(confirm(result["repo"]), "error")
                if result["state"] == "limited":
                    tries[result["repo"]] += 1
                    if tries[result["repo"]] < 3:
                        again.append(result["repo"])
                        continue
                    result["state"] = "error"
                write(result)
            if again:       # GitHub is rationing this visitor: wait until it lets a fetch through
                queue = again + queue
                for pause in WAITS:
                    log(f"GitHub is refusing fetches; waiting {pause} seconds ({len(queue)} repositories left)")
                    sleep(pause)
                    if let_in(again[0]):
                        break
                else:
                    log("GitHub keeps refusing. Stopping here: what was read is kept, and the same command "
                        "goes on from it later.")
                    break
    finally:
        out.close()
        _SCANNER = previous
        if pool is not None:
            pool.shutdown(cancel_futures=True)
    log(f"asked {asked} of {len(todo)} repositories: {dict(states)}; {len(done)} were already done")
    return states


def _entry(record, commit, today):
    entry = {"tier": "unreviewed" if record["level"] == "no_finding" else record["level"], "basis": record["basis"],
             "commit": commit, "reviewed": today, "rules_version": safety.RULES_VERSION}
    if record.get("why"):
        entry["why"] = "Rule scan: " + record["why"]
    second = record.get("scanner")
    if second:
        entry["scanner"] = second
        if second.get("high") and entry["tier"] == "unreviewed":
            entry["tier"] = "caution"
            entry["why"] = ("Automated second scan, not confirmed by a review (" + second["name"] + "): "
                            + ", ".join(second["high"][:6]))[:300]
    return entry


def _second_alarm(m):
    """A needs_review line for a skill only the second scanner raised, else None."""
    held = m.get("safety") or {}
    if held.get("tier") == "caution" and (held.get("scanner") or {}).get("high") and held.get("why", "").startswith("Automated"):
        return {"kind": "scanner", "repo": m["source"]["repo"], "path": m["source"]["path"], "name": m["name"],
                "commit": held.get("commit"), "high": held["scanner"]["high"]}
    return None


def _encoder(model):
    from .build_index import PASSAGE_PREFIX
    from .router import full_model_for_command

    loaded = full_model_for_command(model, here_first=False)
    return lambda texts: loaded.encode([PASSAGE_PREFIX + t for t in texts], batch_size=32,
                                       normalize_embeddings=True, show_progress_bar=False)


def apply(index, work, out, encode=None, allow_drop=0.02, today=None, log=_say, add_new=True):
    """Write OUT: INDEX with the changes WORK/repos.jsonl records. Returns the report it also writes."""
    import faiss
    import numpy as np

    from .build_index import write_indices

    index, work, out = Path(index), Path(work), Path(out)
    if out.resolve() == index.resolve():
        raise ValueError("OUT must be another folder: INDEX is not changed")
    today = today or time.strftime("%Y-%m-%d")
    load = lambda name: json.loads((index / name).read_text(encoding="utf8"))
    meta, trigger_meta, example_meta, info = (load("cli_meta.json"), load("trigger_meta.json"),
                                              load("example_meta.json"), load("model_info.json"))
    rows, by_repo = {}, {}
    for row, m in enumerate(meta):
        source = m.get("source") or {}
        if source.get("repo") and source.get("path"):
            rows[(source["repo"], source["path"])] = row
            by_repo.setdefault(source["repo"], []).append(row)
    listed_repos = {repo.casefold() for repo in by_repo}
    checked = _checked(index)
    current = {repo: entry["commit"] for repo, entry in _repositories(meta, checked).items()}
    written = {t["cli_row"] for t in trigger_meta}

    drop, gone, updates, behind, additions, review, stale = set(), set(), {}, {}, [], [], []
    for repo, result in results(work).items():
        if result["state"] == "gone":
            gone.add(repo)
            drop.update(by_repo.get(repo, ()))
        elif result["state"] == "moved" and repo in by_repo:      # a repository this index lists nothing from is skipped
            if result["previous"] != current.get(repo):     # checked against another index than this one
                stale.append(repo)
                continue
            drop.update(rows[(repo, path)] for path in result["removed"] if (repo, path) in rows)
            checked[repo] = result["commit"]
            for record in result["changed"]:
                row = rows.get((repo, record["path"]))
                if row is None:
                    continue
                held = meta[row].get("safety") or {}
                if held.get("tier") in HELD or DEPTH.get(held.get("basis"), 0) > DEPTH[record["basis"]]:
                    behind[row] = (record, result)
                else:
                    updates[row] = (record, result["commit"])
            additions += [(repo, record, result) for record in result["new"] if (repo, record["path"]) not in rows]
        elif result["state"] == "found" and repo.casefold() not in listed_repos:
            additions += [(repo, record, result) for record in result["new"]]
    if len(drop) > allow_drop * len(meta):
        raise ValueError(f"{len(drop)} of {len(meta)} skills would be dropped, more than {allow_drop:.0%}: look at "
                         f"the gone repositories in {work / RESULTS} first, then pass --allow-drop to go on")

    if not add_new:
        additions = []
    keep = [row for row in range(len(meta)) if row not in drop]
    renumber = {old: new for new, old in enumerate(keep)}
    cli_index = faiss.read_index(str(index / "cli_index.faiss"))
    width = cli_index.d
    vectors = cli_index.reconstruct_n(0, cli_index.ntotal)[keep] if cli_index.ntotal else np.zeros((0, width), "float32")
    sidecar = next(iter(index.glob("description-*.npy")), None)
    described = None if sidecar is None else np.array(np.load(sidecar, mmap_mode="r", allow_pickle=False)[keep])
    new_meta = [dict(meta[row]) for row in keep]

    for row, (record, result) in behind.items():
        m = new_meta[renumber[row]]
        m["safety"] = {**m["safety"], "newer": result["commit"]}
    for row, m in zip(keep, new_meta):      # every skill still waiting, from this run or an earlier one
        held = m.get("safety") or {}
        if held.get("newer"):
            record, result = behind.get(row, ({}, {}))
            review.append({"kind": "review", "repo": m["source"]["repo"], "path": m["source"]["path"],
                           "name": m["name"], "tier": held.get("tier"), "basis": held.get("basis"),
                           "commit": held.get("commit"), "newer": held["newer"],
                           **({"newer_scan": record["level"], "why": record.get("why"),
                               "indexed_commit_still_there": result["history"]} if record else {}),
                           **({"newer_scanner": record["scanner"]} if record.get("scanner") else {})})

    reworded = []
    for row, (record, commit) in updates.items():
        m = new_meta[renumber[row]]
        before, repo = passage(m), m["source"]["repo"]
        source = {**m["source"], "raw_url": RAW.format(repo, commit, record["path"])}
        if record["name"] != m["name"]:
            source["install"] = remote.install(repo, record["name"])
        m.update(name=record["name"], description=record["description"], source=source,
                 safety=_entry(record, commit, today))
        if _second_alarm(m):
            review.append(_second_alarm(m))
        if passage(m) != before:
            reworded.append(renumber[row])
            if row in written:
                review.append({"kind": "phrases", "repo": repo, "path": record["path"], "name": m["name"]})

    fresh, left_out, replaced = [], [], set()
    for repo, record, result in additions:
        siblings = by_repo.get(repo) or ()
        source = {"repo": repo, "path": record["path"], "raw_url": RAW.format(repo, result["commit"], record["path"]),
                  "install": remote.install(repo, record["name"])}
        for key in ("license", "stars"):
            value = result.get(key, meta[siblings[0]]["source"].get(key) if siblings else None)
            if value is not None:
                source[key] = value
        m = {"name": record["name"], "description": record["description"],
             "category": category(record["name"] + " " + record["description"]), "params_schema": {}, "triggers": [],
             "source": source, "safety": _entry(record, result["commit"], today)}
        if _second_alarm(m):
            review.append(_second_alarm(m))
        replaced.add((repo, record["path"]))
        if len(record["description"].strip()) < unlisted.THIN:
            left_out.append((m, "thin", None))
        else:
            fresh.append(m)

    texts = [passage(new_meta[row]) for row in reworded] + [passage(m) for m in fresh]
    if texts:
        encode = encode or _encoder(info["model"])
        encoded = np.asarray(encode(texts), dtype="float32")
        encoded /= np.maximum(np.linalg.norm(encoded, axis=1, keepdims=True), 1e-9)
    for position, row in enumerate(reworded):
        if described is not None:
            described[row] = encoded[position]
        if keep[row] not in written:       # a skill with written phrases keeps their mean as its row vector
            vectors[row] = encoded[position]
    names = {}
    for row, m in enumerate(new_meta):
        names.setdefault(m["name"].casefold(), []).append(row)
    extra = []
    for m, vector in zip(fresh, encoded[len(reworded):] if texts else ()):
        same = names.get(m["name"].casefold(), [])
        if same and described is not None:
            theirs = np.stack([described[row] if row < len(keep) else extra[row - len(keep)] for row in same])
            sims = theirs.astype("float32") @ vector
            best = int(np.argmax(sims))
            if sims[best] >= unlisted.COPY:
                new_meta[same[best]]["copies"] = new_meta[same[best]].get("copies", 0) + 1
                left_out.append((m, "copy", same[best]))
                continue
        names.setdefault(m["name"].casefold(), []).append(len(new_meta))
        new_meta.append(m)
        extra.append(vector)
    added = len(extra)
    if extra:
        vectors = np.concatenate([vectors, np.stack(extra)])
        if described is not None:
            described = np.concatenate([described, np.stack(extra).astype("float16")])

    def carried(name, rows_meta):
        source = faiss.read_index(str(index / f"{name}_index.faiss"))
        positions = [p for p, t in enumerate(rows_meta) if t.get("cli_row") in renumber]
        kept = [{**rows_meta[p], "cli_row": renumber[rows_meta[p]["cli_row"]],
                 "cli_name": new_meta[renumber[rows_meta[p]["cli_row"]]]["name"]} for p in positions]
        if len(positions) == source.ntotal:
            return source, kept
        fewer = faiss.IndexFlatIP(source.d)
        if positions:
            fewer.add(source.reconstruct_n(0, source.ntotal)[positions])
        return fewer, kept

    rebuilt = faiss.IndexFlatIP(width)
    if len(vectors):
        rebuilt.add(np.ascontiguousarray(vectors, dtype="float32"))
    trigger_index, new_triggers = carried("trigger", trigger_meta)
    example_index, new_examples = carried("example", example_meta)
    extras = {key: info[key] for key in ("subset_of",) if key in info}
    write_indices(out, rebuilt, new_meta, trigger_index, new_triggers, example_index, new_examples,
                  model=info["model"], written_trigger_rows=len({t["cli_row"] for t in new_triggers}),
                  refreshed=today, **extras)
    for old in out.glob("description-*.npy"):
        old.unlink()
    if described is not None:
        np.save(vector_path(out, (passage(m) for m in new_meta)), described.astype("float16"))
    orphaned, before = 0, _left_out(index)
    remaining = []
    for m, reason, listed in before:
        source = m.get("source") or {}
        if source.get("repo") in gone or (source.get("repo"), source.get("path")) in replaced:
            continue
        orphaned += listed is not None and listed not in renumber
        remaining.append((m, reason, renumber.get(listed)))
    if remaining or left_out:
        unlisted.save(out / unlisted.FILE_NAME, [*remaining, *left_out])
    else:
        (out / unlisted.FILE_NAME).unlink(missing_ok=True)

    (out / STATE).write_text(json.dumps({"date": today, "checked": {
        repo: commit for repo, commit in sorted(checked.items()) if repo not in gone}}, indent=0), encoding="utf8")
    states = Counter(r["state"] for r in results(work).values())
    report = {
        "repositories": dict(states), "skills_before": len(meta), "skills_after": len(new_meta),
        "dropped": len(drop), "dropped_with_gone_repository": sum(len(by_repo.get(repo, ())) for repo in gone),
        "moved_to_new_commit": len(updates), "reworded": len(reworded),
        "kept_at_checked_commit": sum(r["kind"] == "review" for r in review),
        "kept_at_a_commit_that_is_gone": sum(r.get("indexed_commit_still_there") is False for r in review),
        "phrases_to_rewrite": sum(r["kind"] == "phrases" for r in review),
        "second_scanner_alarms": sum(r["kind"] == "scanner" for r in review),
        "second_scanner_errors": sum("error" in (skill.get("scanner") or {}) for r in results(work).values()
                                     for kind in ("new", "changed") for skill in r.get(kind) or ()),
        "added": added, "added_by_tier": dict(Counter(m["safety"]["tier"] for m in new_meta[len(keep):])),
        "left_out_thin": sum(reason == "thin" for _, reason, _ in left_out),
        "left_out_copy": sum(reason == "copy" for _, reason, _ in left_out),
        "copies_without_their_original": int(orphaned), "checked_against_another_index": len(stale),
        "unread_skill_files": sum(len(r.get("unread") or ()) for r in results(work).values()), "out": str(out),
    }
    work.mkdir(parents=True, exist_ok=True)
    (work / "needs_review.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in review),
                                             encoding="utf8")
    (work / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf8")
    log(json.dumps(report, ensure_ascii=False, indent=1))
    return report


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    parsers = {name: commands.add_parser(name, help=text) for name, text in (
        ("check", "ask the repositories what changed"), ("apply", "write a new index folder with the changes"),
        ("round", "check, then apply"))}
    for name, sub in parsers.items():
        sub.add_argument("index", type=Path)
        sub.add_argument("work", type=Path)
        if name != "check":
            sub.add_argument("out", type=Path)
            sub.add_argument("--allow-drop", type=float, default=0.02,
                             help="largest share of skills a run may drop (default 0.02)")
            sub.add_argument("--no-new", action="store_true", help="do not add new skills")
        if name != "apply":
            sub.add_argument("--repo", action="append", help="only this repository; may be given more than once")
            sub.add_argument("--limit", type=int, help="ask at most this many repositories in this run")
            sub.add_argument("--workers", type=int, default=4)
            sub.add_argument("--new-since", metavar="YYYY-MM-DD",
                             help="also look for repositories created since this date; `last` is the date INDEX "
                                  "was last refreshed")
            sub.add_argument("--max-new", type=int, default=200, help="new repositories read in one run")
            sub.add_argument("--scanner", help="second scanner run on whole skill folders, e.g. the path of "
                                               "Cisco's skill-scanner (default: $SHAULA_SECOND_SCANNER)")
    args = parser.parse_args()
    try:
        if args.command != "apply":
            since = args.new_since
            if since == "last":
                state = args.index / STATE
                if not state.exists():
                    raise ValueError(f"{args.index} was never refreshed: give --new-since a date")
                since = json.loads(state.read_text(encoding="utf8"))["date"]
            states = check(args.index, args.work, args.repo, args.limit, args.workers, since, args.max_new,
                           scanner=args.scanner)
            if args.command == "round" and states.get("error"):
                raise ValueError(f"{states['error']} repositories could not be read; run the same command again to "
                                 "ask them once more, or `apply` to go on without them")
        if args.command != "check":
            apply(args.index, args.work, args.out, allow_drop=args.allow_drop, add_new=not args.no_new)
    except (ValueError, OSError) as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
