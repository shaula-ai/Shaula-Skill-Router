"""One unattended update round for a hosted index.

    shaula-autoupdate ROOT [--scanner PATH] [--workers 4] [--discover] [--keep 3] [--allow-drop 0.02]

ROOT is laid out like this:

    ROOT/current            a symbolic link to the index folder the server reads (--index-dir ROOT/current)
    ROOT/indexes/NAME/      index folders; each round writes a new one
    ROOT/work/STAMP/        what a round read: repos.jsonl, needs_review.jsonl, report.json
    ROOT/rounds.jsonl       one line per round: what happened and why it stopped, if it did
    ROOT/reload             rewritten after a switch; a systemd path unit restarts the server on it
    ROOT/data/              the server's data; submissions.sqlite there holds skills sent in by their authors

A round asks every repository of the current index what changed (shaula-refresh check, with the
second scanner if one is given), writes a new index folder (shaula-refresh apply), and tests it:
it must load, answer searches, keep enough of the skills, and keep hiding skills marked danger.
Only then does `current` point at it and the server get told to reload. If any step fails,
`current` stays as it was. Skills their authors sent in and a person approved are added in the
same round, with the reviewer's tier if they are listed at the commit that was read. Old index folders beyond the newest --keep are deleted, never the one
in use or the one before it.
"""
import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

from . import refresh, submissions as sent_in

QUERIES = ("convert a pdf to word", "我的 docker 容器一直重啟", "write unit tests for a react component",
           "分析 csv 銷售資料畫圖", "review my pull request for security bugs")
KEEP_WORK = 14


def _say(text):
    print(text, flush=True)


def point(root, target):
    """Make ROOT/current a link to target in one step: a server starting meanwhile sees the old or the new one."""
    link, temporary = root / "current", root / f".current-{os.getpid()}"
    if temporary.is_symlink() or temporary.exists():
        temporary.unlink()
    os.symlink(target, temporary, target_is_directory=True)
    os.replace(temporary, link)


def smoke_test(index, before=None, allow_drop=0.02, router_class=None):
    """Problems found in a new index folder ([] when it may be used). before: the index it replaces."""
    problems = []
    meta = json.loads((index / "cli_meta.json").read_text(encoding="utf8"))
    if before is not None:
        old = len(json.loads((before / "cli_meta.json").read_text(encoding="utf8")))
        if len(meta) < old * (1 - allow_drop):
            problems.append(f"{len(meta)} skills, down from {old}")
    hidden = {row for row, m in enumerate(meta) if (m.get("safety") or {}).get("tier") in refresh.HELD}
    if router_class is None:
        from .router import SkillRouter as router_class
    try:
        router = router_class(index_dir=index, user_dir=index / "no-users")
        for query in QUERIES:
            found = router.search(query, k=8, details=True)
            if not found:
                problems.append(f"no result for {query!r}")
            shown = [r["id"] for r in found if r.get("id") in hidden]
            if shown:
                problems.append(f"a skill marked danger was shown for {query!r}: rows {shown}")
    except Exception as exc:      # a folder that does not load must not become current
        problems.append(f"the index does not load or search: {exc}"[:300])
    return problems


def _prune(root, keep, protect, log):
    folders = sorted((p for p in (root / "indexes").iterdir() if p.is_dir()), key=lambda p: p.stat().st_mtime,
                     reverse=True)
    for folder in folders[keep:]:
        if folder.resolve() not in protect:
            shutil.rmtree(folder, ignore_errors=True)
            log(f"deleted old index {folder.name}")
    works = sorted((p for p in (root / "work").iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True)
    for folder in works[KEEP_WORK:]:
        shutil.rmtree(folder, ignore_errors=True)


def round_(root, scanner=None, workers=4, discover=False, keep=3, allow_drop=0.02, log=_say,
           check=refresh.check, apply=refresh.apply, test=smoke_test, switch=point, now=time.time, submissions=None):
    """Run one round; returns the line written to ROOT/rounds.jsonl."""
    root = Path(root)
    stamp = time.strftime("%Y%m%d-%H%M", time.gmtime(now()))
    current = (root / "current").resolve()
    work, out = root / "work" / stamp, root / "indexes" / f"{current.name.split('@')[0]}@{stamp}"
    line = {"started": stamp, "from": current.name, "to": out.name}
    try:
        since = None
        if discover:
            state = current / refresh.STATE
            since = json.loads(state.read_text(encoding="utf8"))["date"] if state.exists() else None
        line["check"] = dict(check(current, work, workers=workers, new_since=since, log=log, scanner=scanner))
        approved = {}
        if submissions is not None:
            held = json.loads((current / "cli_meta.json").read_text(encoding="utf8"))
            approved = sent_in.add_approved(submissions, work, held, log=log)
        report = apply(current, work, out, allow_drop=allow_drop, log=log)
        given, added = sent_in.after_apply(out, approved) if approved else (0, {})
        line["report"] = {key: report.get(key) for key in (
            "skills_before", "skills_after", "dropped", "moved_to_new_commit", "added", "added_by_tier",
            "kept_at_checked_commit", "second_scanner_alarms")}
        problems = test(out, current, allow_drop)
        if problems:
            line.update(outcome="rejected", problems=problems)
            shutil.rmtree(out, ignore_errors=True)
        else:
            switch(root, out)
            (root / "reload").write_text(stamp + "\n", encoding="utf8")
            line["outcome"] = "switched"
            for number, how in added.items():
                submissions.mark_added(number, how)
            if approved:
                line["submissions"] = {"skills_given_review": given, "submissions_added": len(added)}
            _prune(root, keep, {out.resolve(), current}, log)
    except Exception as exc:      # the server keeps the index it has
        line.update(outcome="failed", problems=[f"{type(exc).__name__}: {exc}"[:500]])
        if out.exists() and (root / "current").resolve() != out.resolve():
            shutil.rmtree(out, ignore_errors=True)
    line["finished"] = time.strftime("%Y%m%d-%H%M", time.gmtime(now()))
    with open(root / "rounds.jsonl", "a", encoding="utf8") as file:
        file.write(json.dumps(line, ensure_ascii=False) + "\n")
    log(json.dumps(line, ensure_ascii=False))
    return line


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("root", type=Path)
    parser.add_argument("--scanner", default=os.environ.get("SHAULA_SECOND_SCANNER"),
                        help="second scanner for whole skill folders (default: $SHAULA_SECOND_SCANNER)")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--discover", action="store_true", help="also look for repositories created since the last round")
    parser.add_argument("--keep", type=int, default=3, help="index folders kept, the one in use included")
    parser.add_argument("--allow-drop", type=float, default=0.02)
    args = parser.parse_args()
    if not (args.root / "current").exists():
        sys.exit(f"{args.root / 'current'} does not exist: link it to the first index folder")
    sent = None
    if (args.root / "data" / sent_in.DB_NAME).exists():
        sent = sent_in.Submissions(args.root / "data", start=False)
    line = round_(args.root, args.scanner, args.workers, args.discover, args.keep, args.allow_drop, submissions=sent)
    sys.exit(0 if line["outcome"] == "switched" else 1)


if __name__ == "__main__":
    main()
