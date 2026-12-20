"""Skills a user adds by hand; they are searched together with the index and survive rebuilds.

    shaula-add SOURCE [--trigger PHRASE ...]     SOURCE: a SKILL.md file or its folder, an https
                                                 URL of a SKILL.md, or a raw_url shown by
                                                 `shaula-search --variants`
    shaula-add NAME --trigger PHRASE ...         more phrases for a skill already added
    shaula-add --list
    shaula-add --missing                         added skills that have no trigger phrases yet
    shaula-add --remove NAME

A skill read from a file or a URL goes through the rule scan first (see shaula-scan). What the
scan finds is printed and kept with the skill as its `safety`; a skill with a critical finding
is not added unless --force is given.

Each skill is one JSON file in ~/.shaula/user-skills. Trigger phrases are what a request for the
skill sounds like; a skill with them is matched as closely as a hand-annotated one. Adding a
skill again keeps the phrases it has and appends the new ones.
"""
import argparse
import json
import re
import sys
import urllib.request
from pathlib import Path

from . import safety, unlisted

DEFAULT_DIR = Path.home() / ".shaula" / "user-skills"
_FIELD = re.compile(r"^(name|description):[ \t]*(.*)$")


def load(directory=None):
    directory = Path(directory or DEFAULT_DIR)
    skills = []
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else ():
        try:
            skill = json.loads(path.read_text(encoding="utf8"))
            skills.append({**skill, "name": str(skill["name"]), "user": True})
        except (ValueError, KeyError, TypeError):
            print(f"Ignoring unreadable user skill {path}", file=sys.stderr)
    return skills


def front_matter(text):
    """name and description of a SKILL.md. Handles quoted, plain, folded and continued values."""
    lines = text.lstrip("﻿").splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("No front matter: a SKILL.md starts with a --- block holding name and description")
    fields, key = {}, None
    for line in lines[1:]:
        if line.strip() == "---":
            break
        match = _FIELD.match(line)
        if match:
            key, value = match[1], match[2].strip()
            fields[key] = [] if value[:1] in (">", "|") else [value]
        elif key and line[:1] in (" ", "\t"):
            fields[key].append(line.strip())
        else:
            key = None
    result = {}
    for key, parts in fields.items():
        value = " ".join(part for part in parts if part)
        if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        result[key] = value
    if not result.get("name"):
        raise ValueError("The front matter has no name")
    return {"name": result["name"], "description": result.get("description", "")}


def _scanned(result):
    """The `safety` entry for a rule scan: unreviewed when nothing matched, else the findings' reasons."""
    entry = {"tier": "unreviewed" if result["level"] == "no_finding" else result["level"], "basis": "rule-scan",
             "rules_version": safety.RULES_VERSION}
    if result["findings"]:
        entry["why"] = "Rule scan: " + "; ".join(dict.fromkeys(f["why"] for f in result["findings"]))[:300]
    return entry


def read(source, index_dir=None):
    """Metadata for SOURCE, with the rule scan of what was read as `safety`. A skill the index
    left out is taken from it, without a download and without a scan."""
    if re.match(r"https?://", source):
        known = unlisted.find(index_dir, url=source) if index_dir else []
        if known:
            return known[0][0]
        if not source.startswith("https://"):
            raise ValueError("Only https URLs are fetched")
        with urllib.request.urlopen(source, timeout=30) as reply:
            text = reply.read(1 << 20).decode("utf8", "replace")
        found = safety.scan_text(text)
        return {**front_matter(text), "source": {"raw_url": source},
                "safety": _scanned({"level": safety.level_of(found), "findings": found})}
    path = Path(source).expanduser()
    scanned = path                       # a folder is scanned whole, a file alone
    if path.is_dir():
        path = path / "SKILL.md"
    if not path.is_file():
        raise ValueError(f"No SKILL.md at {path}")
    return {**front_matter(path.read_text(encoding="utf8")), "source": {"path": str(path.resolve())},
            "safety": _scanned(safety.scan(scanned))}


def _file(directory, name):
    return Path(directory) / (re.sub(r"[^\w.-]+", "-", name).strip("-.") + ".json")


def find(name, directory=None):
    """The added skill of this name, or None."""
    return next((s for s in load(directory) if s["name"] == name), None)


def add(skill, triggers=(), directory=None):
    """Save the skill. Phrases it already has in the list are kept; new ones follow, once each."""
    directory = Path(directory or DEFAULT_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    kept = (find(skill["name"], directory) or {}).get("triggers") or ()
    phrases = [t.strip() for t in [*kept, *(skill.get("triggers") or ()), *triggers] if t.strip()]
    skill = {key: value for key, value in skill.items() if key != "user"}
    skill["triggers"] = list(dict.fromkeys(phrases))
    path = _file(directory, skill["name"])
    path.write_text(json.dumps(skill, ensure_ascii=False, indent=2), encoding="utf8")
    return path


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("source", nargs="?")
    parser.add_argument("--trigger", action="append", default=[], metavar="PHRASE",
                        help="a request this skill should answer; repeat for more, in any language")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--missing", action="store_true", help="list added skills without trigger phrases")
    parser.add_argument("--remove", metavar="NAME")
    parser.add_argument("--force", action="store_true", help="add a skill even when the rule scan finds a critical pattern")
    parser.add_argument("--index-dir", help="default: ~/.shaula/indices")
    parser.add_argument("--user-dir", help="default: ~/.shaula/user-skills")
    args = parser.parse_args()
    directory = Path(args.user_dir or DEFAULT_DIR)
    try:
        if args.list:
            print(json.dumps([{key: s[key] for key in ("name", "description", "triggers", "source") if s.get(key)}
                              for s in load(directory)], ensure_ascii=False, indent=2))
        elif args.missing:
            print(json.dumps([{"name": s["name"], "description": s.get("description", "")}
                              for s in load(directory) if not s.get("triggers")], ensure_ascii=False, indent=2))
        elif args.remove:
            paths = [p for p in directory.glob("*.json")
                     if json.loads(p.read_text(encoding="utf8")).get("name") == args.remove]
            if not paths:
                sys.exit(f"No user skill named {args.remove!r}; see shaula-add --list")
            for path in paths:
                path.unlink()
            print(f"Removed {args.remove}")
        elif args.source:
            index_dir = args.index_dir or Path.home() / ".shaula" / "indices"
            known = None if re.match(r"https?://", args.source) or Path(args.source).expanduser().exists()                 else find(args.source, directory)
            skill = known or read(args.source, index_dir)
            found = None if known else skill.get("safety")
            if found and found.get("why"):
                print(f"{found['tier']}: {found['why']}. See every line with shaula-scan.", file=sys.stderr)
                if found["tier"] == "danger":
                    if not args.force:
                        sys.exit("Not added. Read the skill; add it anyway with --force.")
                    skill["safety"] = {**found, "tier": "caution", "why": found["why"] + " (added with --force)"}
            path = add(skill, args.trigger, directory)
            print(f"Added {path}. A running shaula-mcp server sees it after a restart.")
        else:
            parser.error("give a SOURCE, --list, --missing or --remove NAME")
    except (ValueError, OSError) as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
