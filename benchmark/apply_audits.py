"""Add the security audits skills.sh's partners ran to every skill of an index folder, in place.

Usage: python apply_audits.py INDEX [--cache FILE] [--pause SECONDS]

For each skill this asks skills.sh (one request per skill: its repository and name, nothing
else) and stores who audited it, the verdict, the risk level and the date as "audits" in the
skill's "safety" entry. The partners' own text is not stored. Search then shows the verdicts
beside this catalog's review, and marks a skill that any partner failed. Skills no partner has
audited get nothing. Our own tier is not changed: the audits are third parties' opinions.

--cache keeps every answer, so a run that stops can go on where it stopped. The metadata as it
was is kept beside it as cli_meta.before-audits.json.
"""
import argparse
import json
import re
import sys
import time
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
from shaula.router import external  # noqa: E402

_SKILL = re.compile(r"--skill\s+(\S+)")


def skill_name(meta):
    """The name skills.sh files the skill under: the one its install command passes."""
    found = _SKILL.search((meta.get("source") or {}).get("install") or "")
    return found.group(1) if found else meta["name"]


def main(index, cache=None, pause=0.25, ask=external.skills_sh_audits, sleep=time.sleep):
    index = Path(index)
    meta = json.loads((index / "cli_meta.json").read_text(encoding="utf8"))
    cache_path = Path(cache) if cache else None
    answers = json.loads(cache_path.read_text(encoding="utf8")) if cache_path and cache_path.exists() else {}
    failed = 0
    for n, entry in enumerate(meta):
        repo = (entry.get("source") or {}).get("repo")
        if not repo:
            continue
        key = f"{repo}/{skill_name(entry)}"
        if key not in answers:
            try:
                answers[key] = external.audit_brief(ask(repo, skill_name(entry)))
            except ValueError:
                failed += 1
                continue
            sleep(pause)
            if cache_path and len(answers) % 200 == 0:
                cache_path.write_text(json.dumps(answers), encoding="utf8")
                print(f"{n + 1} of {len(meta)}", flush=True)
        if answers[key]:
            entry.setdefault("safety", {"tier": "unreviewed"})["audits"] = answers[key]
        elif entry.get("safety"):
            entry["safety"].pop("audits", None)
    if cache_path:
        cache_path.write_text(json.dumps(answers), encoding="utf8")
    backup = index / "cli_meta.before-audits.json"
    if not backup.exists():
        (index / "cli_meta.json").replace(backup)
    (index / "cli_meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf8")
    audited = [m for m in meta if (m.get("safety") or {}).get("audits")]
    verdicts = Counter(a["status"] for m in audited for a in m["safety"]["audits"])
    print(json.dumps({"skills": len(meta), "audited": len(audited), "not_answered": failed,
                      "any_fail": sum(any(a["status"] == "fail" for a in m["safety"]["audits"]) for m in audited),
                      "any_warn": sum(any(a["status"] == "warn" for a in m["safety"]["audits"]) for m in audited),
                      "verdicts": dict(verdicts)}))
    return meta


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("index", type=Path)
    ap.add_argument("--cache", type=Path)
    ap.add_argument("--pause", type=float, default=0.25)
    args = ap.parse_args()
    main(args.index, args.cache, args.pause)
