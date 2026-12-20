"""Check a skill that is not in the index: fetch its folder from GitHub at one commit and rule-scan it.

    shaula-scan owner/repo [--skill NAME] [--ref BRANCH_TAG_OR_COMMIT]

Nothing fetched is run. The folder goes to a temporary directory through git (hooks off, no
symlinks, no credentials prompt), is read as text by the rule scan, and is deleted. The result
names the commit that was read and an install command pinned to it, so what gets installed is
what was scanned. Needs git on PATH.
"""
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import safety, user_skills

_REPO = re.compile(r"[A-Za-z0-9][\w.-]*/[\w.-]+")
_REF = re.compile(r"[\w][\w./-]*")
_URL = re.compile(r"(?:https://github\.com/)?([^/\s]+/[^/\s#@]+?)(?:\.git)?"
                  r"(?:@([^/\s]+)|/tree/([^/\s]+)(?:/(.+?))?)?/?")
_ROOT_PARTS = ("scripts", "references", "assets", "templates")
_ORIGIN = "https://github.com/{}.git"
MAX_FILES = 2000
MAX_COPIES = 5      # folders of one repository that may declare the same skill name
_WORST = ("danger", "caution", "no_finding")
_GIT = ["git", "-c", "core.symlinks=false", "-c", "core.longpaths=true", "-c", "core.autocrlf=false",
        "-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false", "-c", "protocol.file.allow=never",
        "-c", "protocol.ext.allow=never", "-c", "advice.detachedHead=false"]


def parse(source):
    """(owner/repo, ref or None, folder or None) from `owner/repo`, `owner/repo@ref` or a github.com URL."""
    match = _URL.fullmatch(source.strip())
    if not match or not _REPO.fullmatch(match[1]):
        raise ValueError(f"Not a GitHub repository: {source!r}. Give owner/repo or its https://github.com URL.")
    return match[1], match[2] or match[3], match[4] and match[4].removesuffix("/SKILL.md").strip("/")


def _remove(path):
    def writable(function, target, _):
        os.chmod(target, 0o700)
        function(target)
    shutil.rmtree(path, onerror=writable)


def fetch(repo, dest, ref=None, skill=None, folder=None, timeout=180):
    """Write one skill's folder of `repo` into `dest`. Returns {"commit", "paths", "partial"}.

    The skill is chosen by `folder`, else by `skill` (its folder name, else the name in its front
    matter), else it is the only one in the repository. A repository may carry the same skill in
    several folders, and an installer takes whichever it meets first: all of them are fetched."""
    if not _REPO.fullmatch(repo) or (ref and not _REF.fullmatch(ref)):
        raise ValueError(f"Not a repository and ref: {repo!r} {ref!r}")
    dest = Path(dest)
    env = dict(os.environ, GIT_LFS_SKIP_SMUDGE="1", GIT_TERMINAL_PROMPT="0")

    def git(*args):
        try:
            done = subprocess.run([*_GIT, *args], cwd=dest, env=env, capture_output=True, text=True,
                                  timeout=timeout, encoding="utf8", errors="replace",
                                  stdin=subprocess.DEVNULL)   # an MCP server's stdin is its protocol stream
        except FileNotFoundError:
            raise ValueError("git is needed to fetch a skill and was not found on PATH") from None
        except subprocess.TimeoutExpired:
            raise ValueError(f"Fetching {repo} took more than {timeout} seconds") from None
        if done.returncode:
            raise ValueError(f"git {args[0]} failed for {repo}: {done.stderr.strip()[-300:]}")
        return done.stdout

    def checkout(patterns):
        git("sparse-checkout", "set", "--no-cone", *patterns)
        git("checkout", "-q", "FETCH_HEAD")

    git("init", "-q")
    git("remote", "add", "origin", _ORIGIN.format(repo))
    git("fetch", "-q", "--depth", "1", "--filter=blob:none", "origin", ref or "HEAD")
    commit = git("rev-parse", "FETCH_HEAD").strip()
    files = git("-c", "core.quotepath=false", "ls-tree", "-r", "--name-only", "FETCH_HEAD").splitlines()
    skills = [f for f in files if f == "SKILL.md" or f.endswith("/SKILL.md")]
    if not skills:
        raise ValueError(f"{repo} has no SKILL.md at {commit[:12]}")
    if folder is not None:
        chosen = [f for f in skills if os.path.dirname(f) == folder]
    elif skill:
        chosen = [f for f in skills if os.path.basename(os.path.dirname(f)) == skill]
        if len(chosen) != 1:     # folder names did not settle it: read each skill's own name
            checkout(["SKILL.md"])
            named = [f for f in skills if _name(dest / f) == skill]
            chosen = named if named else chosen
    else:
        chosen = skills
    if not chosen or len(chosen) > (MAX_COPIES if skill and folder is None else 1):
        listed = ", ".join(sorted({os.path.basename(os.path.dirname(f)) or "(root)" for f in skills})[:30])
        raise ValueError(f"{'More than one' if chosen else 'No'} skill matches in {repo}; "
                         f"name one with --skill or give its folder URL. It has: {listed}")
    roots = [os.path.dirname(path) for path in chosen]
    inside = sum(f.startswith(tuple(root + "/" for root in roots if root)) for f in files)
    if inside > MAX_FILES:
        raise ValueError(f"{skill or roots[0]} in {repo} has {inside} files; more than {MAX_FILES} are not fetched")
    # A skill at the repository root: its top-level files and the usual folders, not the whole repository.
    checkout([pattern for root in roots for pattern in
              ([f"/{root}/"] if root else ["/*", "!/*/", *(f"/{part}/" for part in _ROOT_PARTS)])])
    _remove(dest / ".git")
    return {"commit": commit, "paths": sorted(chosen), "partial": "" in roots}


def _name(skill_md):
    try:
        return user_skills.front_matter(skill_md.read_text(encoding="utf8", errors="replace"))["name"]
    except (OSError, ValueError):
        return None


def check(source, skill=None, ref=None):
    """Fetch and rule-scan one skill. Returns its name, the commit read, the scan and a pinned install."""
    repo, url_ref, folder = parse(source)
    with tempfile.TemporaryDirectory(prefix="shaula-check-", ignore_cleanup_errors=True) as temp:
        got = fetch(repo, temp, ref or url_ref, skill, folder)
        roots = [os.path.dirname(path) for path in got["paths"]]
        scans = [safety.scan(Path(temp) / root) for root in roots]
        try:
            meta = user_skills.front_matter((Path(temp) / got["paths"][0]).read_text(encoding="utf8", errors="replace"))
        except ValueError:
            meta = {"name": skill or os.path.basename(roots[0]) or repo.split("/")[1], "description": ""}
    several = len(roots) > 1
    result = {"level": min((s["level"] for s in scans), key=_WORST.index), "rules_version": scans[0]["rules_version"],
              "files_read": sum(s["files_read"] for s in scans),
              "files_not_read": [f"{root}/{name}" if several else name
                                 for root, s in zip(roots, scans) for name in s["files_not_read"]],
              "findings": [{**f, "file": f"{root}/{f['file']}" if several else f["file"]}
                           for root, s in zip(roots, scans) for f in s["findings"]]}
    note = ("Only a rule scan read this skill: nothing matching is not a statement that it is safe."
            if result["level"] == "no_finding" else "Read the findings; a finding is a line to read, not proof of intent.")
    if got["partial"]:
        note += " The skill sits at the repository root: only its top-level files and the usual folders were read."
    if several:
        note += f" {len(roots)} folders of the repository declare this skill; all were read."
    return {"name": meta["name"], "description": meta["description"][:500],
            "source": {"repo": repo, "path": got["paths"][0], "commit": got["commit"],
                       **({"also": got["paths"][1:]} if several else {})},
            "level": result["level"], "basis": "rule-scan", "rules_version": result["rules_version"],
            "files_read": result["files_read"], "files_not_read": result["files_not_read"][:20],
            "findings": [{key: f[key] for key in ("rule", "severity", "file", "line", "why", "text")}
                         for f in result["findings"][:20]],
            "install": install(repo, meta["name"], got["commit"]), "note": note}


def install(repo, name, commit=None):
    """The `skills` command that installs this skill, at one commit when it is known."""
    name = name if re.fullmatch(r"[\w.-]+", name) else '"' + name.replace('"', "") + '"'
    return f"npx skills add {repo}{'@' + commit if commit else ''} --skill {name}"
