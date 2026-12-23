"""Check a skill that is not in the index: fetch its folder from GitHub at one commit and rule-scan it.

    shaula-scan owner/repo [--skill NAME] [--ref BRANCH_TAG_OR_COMMIT]

Nothing fetched is run. git fetches the commit into a temporary folder (hooks off, no credentials
prompt) as git's own objects; the skill's files are read from those as text and never written to
this disk. The result names the commit that was read and an install command pinned to it, so what
gets installed is what was scanned. Needs git 2.29 or newer on PATH.
"""
import bisect
import contextlib
import os
import posixpath
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from . import cwd_guard, safety, user_skills

_REPO = re.compile(r"[A-Za-z0-9][\w.-]*/[\w.-]+")
_REF = re.compile(r"[\w][\w./-]*")
_URL = re.compile(r"(?:https://github\.com/)?([^/\s]+/[^/\s#@]+?)(?:\.git)?"
                  r"(?:@([^/\s]+)|/tree/([^/\s]+)(?:/(.+?))?)?/?")
_ROOT_PARTS = ("scripts", "references", "assets", "templates")
_ORIGIN = "https://github.com/{}.git"
MAX_FILES = 2000
MAX_COPIES = 5                  # different folders of one repository that declare the same skill name and are read
_MAX_LISTING = 64_000_000       # bytes of file names in one commit: some 700,000 files
_MAX_LINKS = 20_000
_MAX_STEPS = 3_000_000          # parts of paths looked at to follow them
_FRONT = 1 << 16                # of a SKILL.md, for the name it gives itself
_MAX_PATH = 4096                # bytes of a file's path: Linux takes no longer one
_WORST = ("danger", "caution", "no_finding")
_GIT = [cwd_guard.program("git"), "-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false", "-c", "protocol.file.allow=never",
        "-c", "protocol.ext.allow=never", "-c", "gc.auto=0", "-c", "maintenance.auto=false"]
# What points git at another repository than the one it is started in. A git hook sets these.
_ELSEWHERE = {"GIT_DIR", "GIT_WORK_TREE", "GIT_IMPLICIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_COMMON_DIR",
              "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_PREFIX", "GIT_SHALLOW_FILE", "GIT_GRAFT_FILE",
              "GIT_REPLACE_REF_BASE"}
_LFS = re.compile(rb"\s*version (?:https://git-lfs\.github\.com/spec/v1|https://hawser\.github\.com/spec/v1|http://git-media\.io/v/2)\s"
                  rb"(?:\s*(?:ext-[\w.-]+|oid|size) [\w:.-]+(?=\s|$))+\s*")
_FILE = ("100644", "100755", "100664")
_LINK, _SUBMODULE = "120000", "160000"


def parse(source):
    """(owner/repo, ref or None, folder or None) from `owner/repo`, `owner/repo@ref` or a github.com URL."""
    match = _URL.fullmatch(source.strip())
    if not match or not _REPO.fullmatch(match[1]):
        raise ValueError(f"Not a GitHub repository: {source!r}. Give owner/repo or its https://github.com URL.")
    return match[1], match[2] or match[3], match[4] and match[4].removesuffix("/SKILL.md").strip("/")


def environment(**more):
    return {**{key: value for key, value in os.environ.items() if key.upper() not in _ELSEWHERE},
            "GIT_LFS_SKIP_SMUDGE": "1", "GIT_TERMINAL_PROMPT": "0", **more}


def run(args, cwd=None, timeout=180, data=None, **env):
    """(exit code, stdout bytes, stderr text) of one git command; code -1 when it took too long.
    Without a GIT_DIR it belongs to no repository: the settings of the one it is started in, which
    may be a stranger's, can name programs for git to run."""
    env.setdefault("GIT_DIR", os.devnull)
    feed = {"input": data.encode("utf8")} if data is not None else {"stdin": subprocess.DEVNULL}   # an MCP server's stdin is its protocol stream
    try:
        done = subprocess.run([*_GIT, *args], cwd=cwd, env=environment(**env), capture_output=True, timeout=timeout, **feed)
    except FileNotFoundError:
        raise ValueError("git is needed to read a repository and was not found on PATH") from None
    except subprocess.TimeoutExpired:
        return -1, b"", f"took more than {timeout:.0f} seconds"
    return done.returncode, done.stdout, done.stderr.decode("utf8", "replace")


class Commit:
    """One commit of a repository, read as git's objects in a temporary folder.

    No file of the repository is written to this disk, no name of it is looked up here, and its
    links are followed within the commit alone: names, links and contents are a stranger's text."""

    def __init__(self, repo, temp, ref=None, options=(), seconds=300, sha256=False, failed=lambda err: ValueError):
        """options: more for every git command. seconds: for everything git does, but reading what
        was fetched. failed: the kind of error for what git printed."""
        self.repo, self._temp, self._options, self._failed = repo, str(temp), list(options), failed
        self._end, self._have = time.monotonic() + seconds, set()
        os.makedirs(self._temp, exist_ok=True)
        self.git("init", "-q", "--bare", "--object-format=" + ("sha256" if sha256 else "sha1"), self._temp)
        self.git("remote", "add", "origin", _ORIGIN.format(repo))
        self.id = self.fetch(ref or "HEAD")

    def git(self, *args, data=None, timeout=180):
        code, out, err = run([*self._options, *args], self._temp, min(timeout, max(1, self._end - time.monotonic())), data,
                             GIT_DIR=self._temp)
        if code:
            command = args[2] if args[0] == "-c" else args[0]
            if command == "init":
                raise ValueError(f"git init failed; git 2.29 or newer is needed: {' '.join(err.split())[-300:]}")
            raise self._failed(err)(f"git {command} failed for {self.repo}: {' '.join(err.split())[-300:]}")
        return out

    def fetch(self, ref):
        """Fetch one commit without the contents of its files. Returns its name."""
        self.git("fetch", "-q", "--depth", "1", "--filter=blob:none", "origin", ref)
        return self.git("rev-parse", "FETCH_HEAD^{commit}").decode().strip()

    def in_time(self):
        """Raise once everything together took too long: a small repository can ask for much work."""
        if time.monotonic() > self._end:
            raise ValueError(f"Reading {self.repo} takes too long")

    @contextlib.contextmanager
    def _stream(self, *args, seconds, feed=subprocess.DEVNULL):
        """A git command whose output is read as it comes. What is not read is not produced."""
        process = subprocess.Popen([*_GIT, *self._options, *args], cwd=self._temp, stdin=feed, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, env=environment(GIT_DIR=self._temp, GIT_NO_LAZY_FETCH="1"))
        clock = threading.Timer(seconds, process.kill)
        clock.daemon = True
        clock.start()
        try:
            yield process
        finally:
            clock.cancel()
            process.kill()
            process.stdout.close()
            process.wait()

    def list(self):
        """Read the name and kind of every file: `paths` in order, `links`, and `refused`, the names
        git would not write or that cannot be told apart, which no honest repository holds."""
        with self._stream("ls-tree", "-r", "-z", "--full-tree", self.id, seconds=max(1, self._end - time.monotonic())) as process:
            raw = process.stdout.read(_MAX_LISTING + 1)
            if len(raw) > _MAX_LISTING:
                raise ValueError(f"{self.repo} lists more files than are read")
            if process.wait():
                raise ValueError(f"git ls-tree failed for {self.repo}")
        self._kind, self.links, self.refused, self._places, self._steps, self._small = {}, {}, [], {}, 0, None
        for entry in raw.split(b"\0"):
            about, _, name = entry.partition(b"\t")
            if not name:
                continue
            path, (mode, _, oid) = name.decode("utf8", "backslashreplace"), about.decode("ascii").split()
            if len(name) > _MAX_PATH or path in self._kind or any(
                    part in ("", ".", "..") or part.casefold() == ".git" for part in path.split("/")):
                self.refused.append(path[:_MAX_PATH])
                continue
            self._kind[path] = mode, oid
            if mode == _LINK:
                self.links[path] = None
        self.paths = sorted(self._kind)
        if self.links:
            read = sorted(self.links)[:_MAX_LINKS]
            self.get(read)
            with contextlib.closing(self.read(read, _MAX_PATH)) as texts:
                for path, text in zip(read, texts):
                    self.links[path] = text.decode("utf8", "backslashreplace") if text and len(text) <= _MAX_PATH else None
        return self

    def _is_folder(self, path):
        return not path or _any_below(self.paths, path)

    def oid(self, path):
        """The name git has for the content of a file or a link; None for anything else."""
        mode, oid = self._kind.get(path) or (None, None)
        return oid if mode in _FILE or mode == _LINK else None

    def get(self, paths):
        """Fetch the contents of these files, all in one request."""
        wanted = {self.oid(path) for path in paths} - self._have - {None}
        if wanted:
            self.git("-c", "fetch.negotiationAlgorithm=noop", "fetch", "-q", "origin", "--no-tags", "--no-write-fetch-head",
                     "--recurse-submodules=no", "--filter=blob:none", "--stdin", data="\n".join(sorted(wanted)) + "\n", timeout=900)
            self._have |= wanted

    def read(self, paths, most):
        """The content of each of these files in turn, once get() has fetched them; of one longer than
        `most` its first `most` + 1 bytes. None for a path that is no file of the commit."""
        oids = [path and self.oid(path) for path in paths]
        with tempfile.TemporaryFile() as feed:
            feed.write("".join(f"{oid}\n" for oid in oids if oid).encode())
            feed.seek(0)
            with self._stream("cat-file", "--batch", seconds=1800, feed=feed) as process:
                out = process.stdout
                for oid in oids:
                    if not oid:
                        yield None
                        continue
                    about = out.readline().split()
                    size = int(about[2]) if len(about) == 3 else -1
                    data = out.read(min(size, most + 1)) if size >= 0 else b""
                    left = size + 1 - len(data)               # git ends each with a line break
                    while left > 0 and (part := out.read(min(left, 1 << 20))):
                        left -= len(part)
                    if size < 0 or left:
                        raise ValueError(f"git could not read a file of {self.repo}")
                    yield data

    def _follow(self, path, before=()):
        """(where a path leads, the links in it) as a POSIX system goes: each link is followed where
        it stands, before a `..` after it counts. None: out of the repository, or in a circle."""
        at, todo, passed = "", path.split("/")[::-1], set()
        while todo:
            self._steps += 1
            if self._steps > _MAX_STEPS:
                raise ValueError(f"{self.repo} holds more links than are followed")
            part = todo.pop()
            if part in ("", "."):
                continue
            if part == "..":
                if not at:
                    return None, passed
                at = _root(at)
                continue
            at = f"{at}/{part}" if at else part
            if at in self.links:
                passed.add(at)
                if at not in self._places:        # where a link leads does not depend on the way to it
                    text = self.links[at]
                    self._places[at] = ((None, set()) if not text or text.startswith("/") or at in before or len(before) >= 64
                                        else self._follow(f"{_root(at)}/{text}", (*before, at)))
                at = self._places[at][0]
                if at is None:
                    return None, passed
            elif todo and at not in self._kind and not self._is_folder(at):       # nothing there: only what it says is left
                return posixpath.normpath("/".join([at, *todo[::-1]])), passed
        return at, passed

    def leads_to(self, path):
        """The file or folder of the commit that a path is, or that its link leads to. None: neither."""
        place = self._follow(path)[0] if self.links else path
        return place if place is not None and place not in self.links and (place in self._kind or self._is_folder(place)) else None

    def may_lead(self, path):
        """Whether a link that leads nowhere for this check may lead to a file on some system. It does
        not when it is written plainly, passes no other link or submodule, and nothing is at its end:
        Windows takes backslashes and drops dots at an end, it and macOS do not tell capitals."""
        text = self.links.get(path)
        if text is None:
            return True
        if text.startswith("/"):              # a place on the computer of whoever made it
            return False
        if not all(re.fullmatch(r"\.{0,2}|\.?[\w@+-](?:[\w@+ .-]*[\w@+-])?", part, re.ASCII) for part in text.split("/")):
            return True
        if self._small is None:
            self._small = {path.casefold(): kind[0] in _FILE for path, kind in self._kind.items()}
        at = _root(path)
        for part in text.split("/"):
            if part == ".." and not at:       # out of the repository, unless it comes back by the folder's name
                return self.repo.split("/")[1].casefold() in text.casefold().split("/")
            at = _root(at) if part == ".." else f"{at}/{part}".lstrip("/") if part not in ("", ".") else at
            if at.casefold() == path.casefold():
                return False
            if self._small.get(at.casefold()) is False:
                return True
        return at.casefold() in self._small

    def through_links(self, changed):
        """The links by which a file among these paths is reached."""
        changed, inside, found, used = set(changed), sorted(changed), set(), {}
        for link in self.links:
            place = self._follow(link)[0]
            for passed in self._places.get(link, (None, ()))[1]:
                used.setdefault(passed, []).append(link)
            if link in changed or place is not None and (place in changed or _any_below(inside, place)):
                found.add(link)
        waiting = [*found, *(link for link in used if link in changed)]
        while waiting:                        # a link that goes through one of these leads there as well
            more = set(used.pop(waiting.pop(), ())) - found
            found |= more
            waiting += more
        return found

    def below(self, root):
        """The files of the skill in a folder. Of a skill at the repository root: the top-level files
        and the usual folders, not the whole repository."""
        if root:
            return self.paths[bisect.bisect_left(self.paths, root + "/"):bisect.bisect_left(self.paths, root + "0")]
        return [path for path in self.paths if "/" not in path or path.split("/")[0] in _ROOT_PARTS]

    def files(self, root):
        """[(name in the skill's folder, the file of the commit that holds its content, None)], or
        (name, None, why) for one whose content is not in the commit."""
        found = []
        for path in self.below(root):
            name, mode = path[len(root) + 1:] if root else path, self._kind[path][0]
            place = path if mode in _FILE else self.leads_to(path) if mode == _LINK else None
            self.in_time()
            if place is not None and self._kind.get(place, ("",))[0] in _FILE:
                found.append((name, place, None))
            elif mode == _LINK and place is not None and self._is_folder(place) and (
                    (place + "/").startswith(root + "/") if root else not place or place.split("/")[0] in _ROOT_PARTS):
                continue                      # a folder of the skill: its files are read under their own names
            elif mode == _SUBMODULE:
                found.append((name, None, "is a folder of another repository (a submodule), which was not read"))
            else:
                found.append((name, None, f"is a link to {safety.printable((self.links.get(path) or 'nowhere')[:100])}, which was not read"))
        return found

    def scan(self, files):
        """The rule scan of what files() listed, once get() has fetched it."""
        def contents(texts):
            for (name, _, why), data in zip(files, texts):
                if data is not None and len(data) < 1024 and _LFS.fullmatch(data):
                    data, why = None, "" if safety.is_quiet(name) else "is kept in Git LFS, outside the commit, and was not read"
                yield name, data, why
        with contextlib.closing(self.read([place for _, place, _ in files], safety._MAX_MEDIA)) as texts:
            return safety.scan_contents(contents(texts))

    def write(self, files, folder):
        """Write what files() listed into a new folder, for a program that reads folders. Returns how
        many were left out: not in the commit, too large, or with a name not every system can hold."""
        left = 0
        with contextlib.closing(self.read([place for _, place, _ in files], safety._MAX_MEDIA)) as texts:
            for (name, _, _), data in zip(files, texts):
                if data is None or len(data) > safety._MAX_MEDIA or not all(map(_plain, name.split("/"))):
                    left += 1
                    continue
                at = Path(folder, *name.split("/"))
                try:
                    at.parent.mkdir(parents=True, exist_ok=True)
                    with at.open("xb") as file:
                        file.write(data)
                except OSError:
                    left += 1
        return left


def _plain(part):
    """Whether a name is one that stays what it is on every system."""
    return bool(re.fullmatch(r"[^\x00-\x1f<>:\"/\\|?*]*[^\x00-\x1f<>:\"/\\|?* .]", part)) and not re.fullmatch(
        r"(?i:con|prn|aux|nul|conin\$|conout\$|com.|lpt.)(?:[. ].*)?|(?i:\.git|git~\d+)", part)


def _root(path):
    return path.rpartition("/")[0]


def _any_below(paths, folder):
    """Whether one of these sorted paths lies in a folder."""
    at = bisect.bisect_left(paths, folder + "/")
    return not folder and bool(paths) or at < len(paths) and paths[at].startswith(folder + "/")


def _same(name):
    """A name as it is compared: installers do not tell capitals from small letters."""
    return " ".join(name.split()).casefold()


def choose(commit, skill=None, folder=None):
    """([SKILL.md], [(SKILL.md, why)], about, certain): the files that declare the skill asked for;
    those that may but were not read; the name and description of the first; and whether that name
    is what every reader makes of it.

    The skill is chosen by `folder`, else by `skill` (the name in its front matter, else its folder's
    name), else it is the only one in the repository. A repository may carry the same skill in
    several folders, and an installer takes whichever it meets first, by the name a skill gives
    itself: every folder that gives itself that name belongs to it."""
    skills = [path for path in commit.paths if path == "SKILL.md" or path.endswith("/SKILL.md")]
    if not skills:
        raise ValueError(f"{commit.repo} has no SKILL.md at {commit.id[:12]}")
    every = [path for path in commit.paths if path.rpartition("/")[2].casefold() == "skill.md"]    # one name on Windows and macOS
    names, unclear, closed, unread, room = {}, {}, {}, 0, 4_000_000
    if skill or folder is not None or len(skills) == 1 < len(every):
        places = [commit.leads_to(path) for path in every]
        commit.get(places)
        with contextlib.closing(commit.read(places, _FRONT)) as texts:
            for path, data in zip(every, texts):
                commit.in_time()
                names[path], doubt = user_skills.declared(data) if data is not None else (None, None)
                if data is None:
                    if commit.may_lead(path):
                        closed[path] = "is a link this check cannot follow"
                elif doubt == user_skills.UNREADABLE:
                    closed[path] = "gives its name in a way this check cannot read"
                elif len(data) < 1024 and _LFS.fullmatch(data):
                    closed[path] = "is kept in Git LFS, outside the commit"
                elif doubt is not None and len(data) > _FRONT:
                    closed[path] = "starts with a block too long to read"
                elif doubt and len(doubt) <= room:
                    unclear[path], room = doubt, room - len(doubt)
                elif doubt:
                    unread += 1
    chosen = skills
    if folder is not None:
        chosen = [path for path in skills if _root(path) == folder]
    elif skill:
        chosen = [path for path in skills if names[path] == _same(skill)] or [
            path for path in skills if _root(path).rpartition("/")[2] == skill]
    wanted = {names.get(path) for path in chosen} - {None}
    if not chosen or len(chosen) > 1 and not (skill or folder is not None) or len(wanted) > 1:
        listed = ", ".join(sorted({_root(path).rpartition("/")[2] or "(root)" for path in skills})[:30])
        raise ValueError(f"{'More than one' if chosen else 'No'} skill matches in {commit.repo}; "
                         f"name one with --skill or give its folder URL. It has: {listed}")
    place = commit.leads_to(chosen[0])
    commit.get([place])
    with contextlib.closing(commit.read([place], safety._MAX_BYTES)) as texts:
        text = next(texts) or b""
    try:
        about = user_skills.front_matter(text.decode("utf8", errors="replace"))
    except ValueError:
        about = {"name": skill or _root(chosen[0]).rpartition("/")[2] or commit.repo.split("/")[1], "description": ""}
    certain = user_skills.declared(text[:_FRONT])[0] == _same(about["name"])
    wanted.add(_same(about["name"]))             # the install command will name this one
    chosen, taken = [*chosen], {_root(path) for path in chosen}
    for path in every:
        if names.get(path) in wanted and _root(path) not in taken:
            chosen.append(path)
            taken.add(_root(path))
    notes = [(path, "gives its name in a way this check cannot read: it may be the same skill")
             for path, text in unclear.items() if _root(path) not in taken and any(re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", text) for name in wanted)]
    notes += [(path, f"{why}: it may be the same skill") for path, why in closed.items() if _root(path) not in taken]
    if unread:
        notes.append(("SKILL.md", f"{unread} more skills give their names in a way this check cannot read: one may be the same skill"))
    return chosen, notes, about, certain


def check(source, skill=None, ref=None):
    """Fetch and rule-scan one skill. Returns its name, the commit read, the scan and a pinned install."""
    repo, url_ref, folder = parse(source)
    ref = ref or url_ref
    if ref and not _REF.fullmatch(ref):
        raise ValueError(f"Not a branch, tag or commit: {ref!r}")
    with tempfile.TemporaryDirectory(prefix="shaula-check-", ignore_cleanup_errors=True) as temp:
        commit = Commit(repo, temp, ref).list()
        if commit.refused:
            raise ValueError(f"{repo} holds file names git refuses or that cannot be told apart, such as "
                             f"{commit.refused[0][:200]!r}; it was not read")
        chosen, notes, about, certain = choose(commit, skill, folder)
        different = {}                       # {the files of a folder: the first folder that holds just these}
        read = []
        for path in chosen:
            commit.in_time()
            size = len(commit.below(_root(path)))
            if size > MAX_FILES and len(chosen) == 1:
                raise ValueError(f"{_root(path) or 'The root'} in {repo} has {size} files; more than {MAX_FILES} are not read")
            files = commit.files(_root(path)) if size <= MAX_FILES else None
            same = files and tuple((name, commit.oid(place), why) for name, place, why in files)
            if files is None or same not in different and len(different) == MAX_COPIES:
                notes.append((path, "declares the same skill and was not read"))
                continue
            different.setdefault(same, (_root(path), files))
            read.append(path)
        roots, chosen = [root for root, _ in different.values()], read
        # Installers fetch these as well. One in the skill's own folder is a finding already.
        modules = [path + "/" for path in commit.paths if commit._kind[path][0] == _SUBMODULE and "" not in roots
                   and not any(path.startswith(root + "/") for root in roots)]
        if not chosen:
            raise ValueError(f"Every folder of this skill in {repo} has more than {MAX_FILES} files, which are not read")
        commit.get(place for _, files in different.values() for _, place, _ in files)
        scans = [commit.scan(files) for _, files in different.values()]
    several = len(roots) > 1
    findings = [{**f, "file": posixpath.join(root, f["file"]) if several else f["file"]}
                for root, one in zip(roots, scans) for f in one["findings"]]
    findings += [safety._finding("not-fetched", "unreadable", safety.HIGH, path, why) for path, why in notes]
    findings.sort(key=lambda f: (safety._ORDER[f["severity"]], f["rule"] != "not-fetched"))
    level = safety.level_of(findings)
    unread = safety.by_weight([posixpath.join(root, name) if several else name
                               for root, one in zip(roots, scans) for name in one["files_not_read"]])
    note = ("Only a rule scan read this skill: nothing matching is not a statement that it is safe."
            if level == "no_finding" else "Read the findings; a finding is a line to read, not proof of intent.")
    if "" in roots:
        unread += sorted({path.split("/")[0] + "/" for path in commit.paths if "/" in path} - {f"{part}/" for part in _ROOT_PARTS})
        note += (" The skill sits at the repository root: only its top-level files and the folders "
                 f"{', '.join(_ROOT_PARTS)} were read.")
    if modules:
        unread += modules
        note += " A folder of another repository (a submodule) was not looked into; it may hold the same skill."
    if len(chosen) > 1:
        note += f" {len(chosen)} folders of the repository declare this skill and were read."
    command = install(repo, about["name"] if certain else "", commit.id)
    if " --skill " not in command:
        note += (" The install command does not name the skill, because its SKILL.md gives no name that is read the same "
                 "everywhere, or one a shell could act on: choose it from the list the command shows.")
    return {"name": about["name"], "description": about["description"][:500],
            "source": {"repo": repo, "path": chosen[0], "commit": commit.id, **({"also": chosen[1:21]} if len(chosen) > 1 else {})},
            "level": level, "basis": "rule-scan", "rules_version": safety.RULES_VERSION,
            "files_read": sum(one["files_read"] for one in scans), "files_not_read": unread[:20],
            **({"files_not_read_in_all": len(unread)} if len(unread) > 20 else {}),
            "findings": [{key: f[key] for key in ("rule", "severity", "file", "line", "why", "text")} for f in findings[:20]],
            **({"findings_in_all": len(findings)} if len(findings) > 20 else {}),
            "install": command, "note": note}


def install(repo, name, commit=None):
    """The `skills` command that installs this skill, at one commit when it is known. The name is a
    stranger's text and the command is meant to be run: a name a shell could act on is left out."""
    quoted = safety.for_shell(name)
    return f"npx skills add {repo}{'@' + commit if commit else ''}" + (f" --skill {quoted}" if quoted else "")
