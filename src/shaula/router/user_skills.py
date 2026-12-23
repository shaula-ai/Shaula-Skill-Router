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
import hashlib
import json
import os
import re
import sys
import urllib.request
from pathlib import Path

from . import safety, unlisted

DEFAULT_DIR = Path.home() / ".shaula" / "user-skills"
_FIELD = re.compile(r"^(name|description):[ \t]*(.*)$")
_ESCAPE = re.compile(r"\\(?:x([0-9a-fA-F]{2})|u([0-9a-fA-F]{4})|U([0-9a-fA-F]{8})|(\n[ \t]*)|(.))")      # in YAML's double quotes
_BARE_QUOTE = re.compile(r'(?<!\\)(?:\\\\)*"')      # a quotation mark no backslash escapes


def _whole(text):
    """The text without half characters. A description cut to a length by JavaScript can end in half
    an emoji (U+D83C), which neither the search model nor a reply can hold."""
    return text.encode("utf8", "replace").decode("utf8")


def load(directory=None):
    directory = Path(directory or DEFAULT_DIR)
    skills = []
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else ():
        try:
            skill = json.loads(path.read_text(encoding="utf8"))
            skill = json.loads(_whole(json.dumps(skill, ensure_ascii=False)))
            skills.append({**skill, "name": str(skill["name"]), "user": True})
        except (ValueError, KeyError, TypeError):
            print(f"Ignoring unreadable user skill {path}", file=sys.stderr)
    return skills


def here(skill):
    """The path of the skill's SKILL.md on this machine, or None. A skill taken from an index's
    unlisted ones has its path inside the repository instead."""
    source = skill.get("source")
    path = source.get("path") if isinstance(source, dict) else None
    path = os.path.expanduser(path) if isinstance(path, str) else ""
    return path if os.path.isabs(path) and "\0" not in path else None


_CLEAN = ("unreviewed", "no_finding")


def _tier(skill):
    return skill["safety"].get("tier") if isinstance(skill.get("safety"), dict) else None


_said = set()


def _note(text):
    """A line for the user, once: the skills are put together more than once in a run."""
    if text not in _said:
        _said.add(text)
        print(safety.printable(text), file=sys.stderr)


def _real(path):
    return os.path.normcase(os.path.realpath(path))


def _state(scanned):
    """What changes when the files a scan read change: the text of the SKILL.md, and the names, sizes
    and times of the files beside it. `scanned` is the folder, or the SKILL.md alone. The .git folder
    and .pyc files are left out: git and Python write them without anyone changing the skill."""
    scanned = Path(scanned)
    try:
        digest = hashlib.sha256((scanned / "SKILL.md" if scanned.is_dir() else scanned).read_bytes())
        for name, kind, about in safety.files_of(scanned, {".git"}) if scanned.is_dir() else ():
            if about and not name.endswith(".pyc"):
                # On Windows st_ctime is when the file was made, elsewhere when anything about it changed.
                digest.update(f"{name}\0{kind}\0{about.st_size}\0{about.st_mtime_ns}\0"
                              f"{0 if os.name == 'nt' else about.st_ctime_ns}\n".encode("utf8", "replace"))
    except OSError:
        return None
    return digest.hexdigest()


def _unchanged(skill):
    """Whether the files a label was given to are still the ones the scan read. A skill added by its
    address has none here to compare: its label holds unless a version before 0.3.4 gave it."""
    scanned, source = skill.get("scanned"), skill.get("source")
    if here(skill) is None:
        return not (isinstance(source, dict) and set(source) == {"raw_url"} and skill["safety"].get("basis") == "rule-scan")
    return (isinstance(scanned, dict) and isinstance(scanned.get("path"), str)
            and scanned.get("state") == (_state(scanned["path"]) or ""))


def together(added, installed):
    """The skills added with shaula-add and the ones found installed, each skill once. One that is
    in both (phrases were added to an installed skill) keeps the added entry, which has the
    phrases, and gains the agents it is installed for."""
    def place(skill):
        path = here(skill)
        return path and _real(path)

    result, by_place, places, moved, stale = [], {}, {place(skill) for skill in installed}, {}, {}
    places.update(_real(path) for skill in installed for path in skill.get("copies", ()))

    def weight(skill):                        # which of two labels of one file counts
        return bool(_tier(skill)), id(skill) not in stale, _tier(skill) not in _CLEAN

    def keep(skill, other, old):              # the label of another entry; old: its scan read other files
        if not old:
            stale.pop(id(skill), None)
        elif _tier(other) in _CLEAN or _tier(skill):
            return
        else:
            stale[id(skill)] = skill
        skill["safety"] = other["safety"]

    for skill in map(dict, added):
        spot = place(skill)
        if spot and spot not in places and not os.path.isfile(spot):
            old = moved.setdefault(words(skill), skill)       # its folder was moved or deleted: only the phrases are left
            old["triggers"] = _both(old, skill)
            continue
        # A label is about the files the scan read. Once they changed, a clean one says nothing about them.
        if _tier(skill) and not _unchanged(skill):
            stale[id(skill)] = skill
            if _tier(skill) in _CLEAN:
                del skill["safety"]
        if spot in by_place:                  # one file, added again after its name had changed
            same = by_place[spot]
            same["triggers"] = _both(same, skill)
            if weight(skill) > weight(same):
                keep(same, skill, id(skill) in stale)
            try:
                same.update(front_matter(Path(spot).read_text(encoding="utf8", errors="replace")))
            except (OSError, ValueError):
                pass
            continue
        result.append(skill)
        if spot:
            by_place[spot] = skill
    # The same file or a copy an agent has of it, or for a skill added by its address one with the
    # same words. Any other copy is a skill of its own: it may be an older one.
    by_words = {words(skill): skill for skill in result if place(skill) is None}
    unmatched = []
    for skill in map(dict, installed):
        spots = skill.pop("copies", ())
        copies = [by_place[spot] for spot in map(_real, spots) if spot in by_place]
        same = by_place.get(place(skill))
        if same is not None or not copies:
            same = same or (None if skill.get("project") else by_words.get(words(skill)))   # anyone can give a project's skill the user's words
            if same is None:
                unmatched.append((skill, [here(skill), *spots]))
                result.append(skill)
                continue
            if place(same) != place(skill):   # that scan read another file
                if _tier(same) in (None, *_CLEAN):
                    same.pop("safety", None)
                else:
                    stale[id(same)] = same
            same["source"] = skill["source"]
        else:
            same = copies[0]
        same.update({key: skill[key] for key in ("name", "description") if key in skill})      # as it is now
        same["installed"] = list(dict.fromkeys([*(same.get("installed") or ()), *(skill.get("installed") or ())]))
        for other in copies:                  # two copies of one skill were added
            if other is not same and any(other is one for one in result):
                same["triggers"] = _both(same, other)
                result = [one for one in result if one is not other]
    # The phrases of a skill whose file is gone go to the same skill where it is now: one of the user's
    # own with its words, the next version of its plugin, or a project's when it was a project's.
    for key, old in list(moved.items()):
        fits = [skill for skill, _ in unmatched if words(skill) == key and (not skill.get("project") or _of_a_project(here(old)))]
        newer = [(_made(path), n) for n, (skill, paths) in enumerate(unmatched) for path in paths
                 if skill["name"].casefold() == key[0] and _next_version(here(old), path)]
        if fits or newer:
            skill = min(fits, key=lambda skill: bool(skill.get("project"))) if fits else unmatched[max(newer)[1]][0]
            skill["triggers"] = _both(skill, old)
            if _tier(old) and _tier(old) not in _CLEAN:
                keep(skill, old, True)
            del moved[key]
    changed = [skill["name"] for skill in result if id(skill) in stale]
    if changed:
        _note(f"Not scanned as they are now: {safety.listed(changed)}. They were added with an older version, or their files "
              "changed since. Add an installed one again by its folder (shaula-installed shows it), any other as before.")
    if moved:
        _note(f"Not searched, as their files are gone: {safety.listed([skill['name'] for skill in moved.values()])}. "
              "Add them again from where they are now, or remove them with shaula-add --remove NAME.")
    return result


def _both(one, other):
    return list(dict.fromkeys([*(one.get("triggers") or ()), *(other.get("triggers") or ())]))


def _made(path):
    try:
        return os.path.getmtime(os.path.dirname(path))
    except OSError:
        return 0


def _users_own(path):
    """Whether a file lies in one of the places the user's own skills are installed in."""
    from .installed import roots             # that module needs this one

    at = _real(path) + os.sep
    return any(at.startswith(_real(folder) + os.sep) for folder, _, project in roots() if not project)


def _of_a_project(path):
    """Whether a SKILL.md lies where a project keeps its skills, and in no place of the user's own."""
    parts = Path(path).parts
    return not _users_own(path) and any(
        parts[n] in (".claude", ".agents", ".codex") and parts[n + 1] == "skills" and _real(Path(*parts[:n])) != _real(Path.home())
        for n in range(1, len(parts) - 1))


def _next_version(old, new):
    """Whether two files are one skill in two versions of a plugin: .../plugins/cache/MARKET/PLUGIN/VERSION/..."""
    if not old or not new:
        return False
    old, new = ([os.path.normcase(part) for part in Path(path).parts] for path in (old, new))
    other = [n for n, (a, b) in enumerate(zip(old, new)) if a != b]
    return len(old) == len(new) and len(other) == 1 and other[0] > 4 and old[other[0] - 4:other[0] - 2] == ["plugins", "cache"]


def words(skill):
    """What makes two skills the same one: the name and the description."""
    return skill["name"].casefold(), " ".join(str(skill.get("description") or "").split()).casefold()


def own_first(rows, skills):
    """The rows in the same order, but of a project's copy of one of the user's own skills and that
    skill, the user's own stands first."""
    rows, places = list(rows), {}
    for at, row in enumerate(rows):
        places.setdefault(words(skills[row]), []).append(at)
    for held in places.values():
        for at, row in zip(held, sorted((rows[at] for at in held), key=lambda row: bool(skills[row].get("project")))):
            rows[at] = row
    return rows


def _unquoted(value):
    """The text of a front matter value: YAML's quotes and what they escape are not part of it."""
    if len(value) > 1 and value[0] == value[-1] == "'":
        return value[1:-1].replace("''", "'")
    if len(value) > 1 and value[0] == value[-1] == '"' and not _BARE_QUOTE.search(value[1:-1]):
        try:
            return _whole(" ".join(json.loads(value, strict=False).split()))
        except ValueError:                    # an escape YAML knows and JSON does not
            return value[1:-1]
    return value


def front_matter(text):
    """name and description of a SKILL.md. Handles quoted, plain, folded and continued values."""
    lines = text.lstrip("﻿").splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("No front matter: a SKILL.md starts with a --- block holding name and description")
    fields, key, blocks = {}, None, set()
    for line in lines[1:]:
        if line.strip() == "---":
            break
        match = _FIELD.match(line)
        if match:
            key, value = match[1], match[2].strip()
            fields[key] = [] if value[:1] in (">", "|") else [value]
            blocks = blocks | {key} if value[:1] in (">", "|") else blocks - {key}
        elif key and line[:1] in (" ", "\t"):
            fields[key].append(line.strip())
        elif line.strip():                    # a blank line does not end a description
            key = None
    result = {}
    for key, parts in fields.items():
        value = " ".join(part for part in parts if part)
        if key == "name" and key not in blocks:              # `name: foo  # a comment`
            value = re.sub(r"""^("(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^"'].*?)(?<![ \t])[ \t]+#.*$""", r"\1", value)
        result[key] = value if key in blocks else _unquoted(value)      # quotes inside a > or | block are text
    if not result.get("name"):
        raise ValueError("The front matter has no name")
    # Agents allow 64 and 1,024 characters; much longer ones would fill a reply on their own.
    return {"name": result["name"][:200], "description": result.get("description", "")[:4000]}


UNREADABLE = "\0"
_CONTROL = "[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ufeff]"


def declared(data):
    """(name, doubt) for the start of a SKILL.md: the name it gives itself, for comparing, or None.
    YAML can write one name in many ways, and an installer reads them all. Only a plain way of writing
    counts as certain. Else `doubt` is the text, for looking whether a name is in it, or UNREADABLE."""
    text = data.decode("utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf8", "replace").lstrip("\ufeff")
    first, *lines = re.split(r"\r*\n", text) if "\n" in text else text.split("\r")
    if not first.startswith("---") or first.startswith("----"):
        return None, None
    ends = [n for n, line in enumerate(lines) if line.startswith("---")]
    empty = ends[:1] == [0]                   # some readers take the next block then
    ends = ends[empty:]
    lines = lines[empty:ends[0]] if ends else lines[empty:]
    if any("\r" in line for line in lines):   # the end of a line for some readers only
        return None, UNREADABLE
    sure, names, key = first.strip() == "---", [], None
    for line in lines:
        sure = sure and not re.search(_CONTROL + "|[\u2028\u2029]", line)
        match = re.match(r"([A-Za-z_][\w.-]*)[ \t]*:(?:[ \t]+(.*)|)$", line)
        started = key == "name" and any(part and part[0] != "#" for part in names[-1])
        if match:
            key = match[1]
            if key == "name":
                names.append([(match[2] or "").strip(" \t")])
        elif line[:1] in (" ", "\t") or re.match(r"-(?:\s|$)", line):
            if key == "name":
                names[-1].append(line.strip(" \t"))
            # In quotes or in a block a line with a # is text, elsewhere it is a comment.
            sure = sure and key is not None and not (started and line.lstrip().startswith("#"))
        elif line.startswith("#"):
            key = None if started else key
        elif line.strip():
            # Another key, a key written in another way, the name on a line of its own, or no YAML.
            if not re.match(r"[^\s\"'{\[?&*!<:][^#\"']*?:(?:[ \t]|$)", line) and (
                    line.startswith(("{", "?", "&", "*", "!", "<<")) or "name" in _ESCAPE.sub(_unescaped, line)
                    or key == "name" and not started):
                sure = False
            key = "another"
    if sure and not names:
        return None, None if ends else ""     # the block goes on after what was read
    name = None
    if sure and ends and not empty and len(names) == 1:
        start, *more = names[0]
        parts = [part for part in names[0] if part and part[0] != "#"]
        whole = " ".join(parts)
        if re.fullmatch(r"[|>][+-]?(?:[ \t]+#.*)?", start):
            name = " ".join(more)
        elif match := re.fullmatch(r"'((?:[^']|'')*)'\s*(?:#.*)?", whole):
            name = match[1].replace("''", "'")
        elif match := re.fullmatch(r'"([^"\\]*)"\s*(?:#.*)?', whole):
            name = match[1]
        elif not whole or whole[0] not in "'\"|>!&*{[@`%":
            name = " ".join(re.sub(r"(?:^|[ \t])#.*", "", part) for part in parts)
    if name is not None:
        return " ".join(name.split()).casefold() or None, None
    text = "\n".join(lines)
    # As it stands, and with what a quoted text may escape: 'fo''o', "f\x6fo", or a line that goes on.
    ways = {text, text.replace("''", "'"), _ESCAPE.sub(_unescaped, text).encode("utf-16", "surrogatepass").decode("utf-16", "replace")}
    if any("\x1b" in way or "\x9b" in way for way in ways):       # what a terminal takes for a command an installer leaves out
        return None, UNREADABLE
    ways |= {re.sub(_CONTROL, "", way) for way in ways}
    return None, "\n".join(" ".join(way.split()) for way in ways).casefold()


def _unescaped(match):
    code = match[1] or match[2] or match[3]
    if code:
        return chr(int(code, 16)) if int(code, 16) < 0x110000 else ""
    return "" if match[4] else {"a": "\a", "b": "\b", "e": "\x1b", "0": "\0", "v": "\v", "f": "\f"}.get(match[5]) or (
        " " if match[5] in "tnrNLP_ \t" else match[5])


def _scanned(result, basis="rule-scan"):
    """The `safety` entry for a rule scan: unreviewed when nothing matched, else the findings' reasons.
    The basis is rule-scan-md when only the SKILL.md was read, not the files beside it."""
    entry = {"tier": "unreviewed" if result["level"] == "no_finding" else result["level"], "basis": basis,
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
            data = reply.read(safety._MAX_BYTES + 1)
        text, found = data.decode("utf8", "replace"), safety.scan_bytes(data)[0]
        return {**front_matter(text), "source": {"raw_url": source},
                "safety": _scanned({"level": safety.level_of(found), "findings": found}, "rule-scan-md")}
    path = Path(source).expanduser()
    scanned = path                       # a folder is scanned whole, a file alone
    if path.is_dir():
        path = path / "SKILL.md"
    if not path.is_file():
        raise ValueError(f"No SKILL.md at {path}")
    basis = "rule-scan" if scanned.is_dir() else "rule-scan-md"
    state, found = {"path": str(scanned.resolve()), "state": _state(scanned.resolve())}, safety.scan(scanned)
    if found["files_not_read"]:
        print("Not read by the scan:", safety.listed(found["files_not_read"]), file=sys.stderr)
    return {**front_matter(path.read_text(encoding="utf8")), "source": {"path": str(path.resolve())},
            "safety": _scanned(found, basis), "scanned": state}


def _file(directory, name):
    return Path(directory) / (re.sub(r"[^\w.-]+", "-", name).strip("-.") + ".json")


def find(name, directory=None):
    """The added skill of this name, or None."""
    return next((s for s in load(directory) if s["name"] == name), None)


def _origin(skill):
    """Where a skill came from: its file while that exists, or its address."""
    source, path = skill.get("source"), here(skill)
    if path:
        return os.path.normcase(os.path.realpath(path)) if os.path.isfile(path) else None
    return source.get("raw_url") if isinstance(source, dict) else None


def replaced(skill, directory=None):
    """Where the added skill comes from that this one would take the place of, or None."""
    known, new = _origin(find(skill["name"], directory) or {}), _origin(skill)
    return known if known and new and known != new else None


def add(skill, triggers=(), directory=None, replace=False):
    """Save the skill. Phrases it already has in the list are kept; new ones follow, once each. A
    skill of the same name from another place is replaced only when `replace` says so."""
    directory = Path(directory or DEFAULT_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    known = find(skill["name"], directory) or {}
    # Added by its address before, and installed since: the same skill, by the user's own doing.
    installed = here(skill) and not here(known) and known and words(known) == words(skill) and _users_own(here(skill))
    if not replace and not installed and replaced(skill, directory):
        raise ValueError(f"{skill['name']!r} is already added, from {replaced(skill, directory)}. To put this one in its "
                         "place, add it with --force.")
    kept = known.get("triggers") or ()
    phrases = [t.strip() for t in [*kept, *(skill.get("triggers") or ()), *triggers] if t.strip()]
    skill = {key: value for key, value in skill.items() if key != "user"}
    skill["triggers"] = list(dict.fromkeys(phrases))
    path = _file(directory, skill["name"])
    other = next((s["name"] for s in load(directory) if _file(directory, s["name"]) == path), skill["name"])
    if other != skill["name"]:
        raise ValueError(f"{skill['name']!r} would replace the added skill {other!r}, which is kept in the same file. "
                         f"Remove that one first: shaula-add --remove {other!r}")
    temp = path.with_suffix(".tmp")           # written whole or not at all
    temp.write_bytes(_whole(json.dumps(skill, ensure_ascii=False, indent=2)).encode("utf8"))
    os.replace(temp, path)
    return path


def _name_in(path):
    """The name of the skill a file holds; a file that cannot be read goes by its own name."""
    try:
        return json.loads(path.read_text(encoding="utf8"))["name"]
    except (ValueError, KeyError, TypeError):
        return path.stem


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
    parser.add_argument("--force", action="store_true", help="add a skill even when the rule scan finds a critical pattern, or in "
                        "place of another one of the same name")
    parser.add_argument("--index-dir", help="default: ~/.shaula/indices")
    parser.add_argument("--user-dir", help="default: ~/.shaula/user-skills")
    args = parser.parse_args()
    directory = Path(args.user_dir or DEFAULT_DIR)
    try:
        if args.list:
            print(safety.as_json([{key: s[key] for key in ("name", "description", "triggers", "source") if s.get(key)}
                                  for s in load(directory)]))
        elif args.missing:
            print(safety.as_json([{"name": s["name"], "description": s.get("description", "")}
                                  for s in load(directory) if not s.get("triggers")]))
        elif args.remove:
            paths = [p for p in directory.glob("*.json") if _name_in(p) == args.remove]
            if not paths:
                sys.exit(f"No user skill named {args.remove!r}; see shaula-add --list")
            for path in paths:
                path.unlink()
            print(f"Removed {args.remove}")
        elif args.source:
            index_dir = args.index_dir or Path.home() / ".shaula" / "indices"
            # A bare name is the skill added under it, whatever folders the project worked in holds.
            at = os.path.expanduser(args.source)
            known = None if re.search(r"[\\/]", args.source) and os.path.exists(at) else find(args.source, directory)
            if known and here(known) and os.path.realpath(os.path.join(at, "SKILL.md")) == os.path.realpath(here(known)):
                known = None                  # the folder of that name here is that very skill: read it again
            if known and os.path.exists(at):
                print(f"This is the skill already added. For the folder of that name here, give ./{args.source}", file=sys.stderr)
            skill = known or read(args.source, index_dir)
            found, other = None if known else skill.get("safety"), None if known else replaced(skill, directory)
            if found and found.get("why"):
                print(f"{found['tier']}: {found['why']}. See every line with shaula-scan.", file=sys.stderr)
                if found["tier"] == "danger":
                    if not args.force:
                        sys.exit("Not added. Read the skill; add it anyway with --force."
                                 + (f" That would also put it in the place of the {skill['name']!r} added from {other}." if other else ""))
                    skill["safety"] = {**found, "tier": "caution", "why": found["why"] + " (added with --force)"}
            path = add(skill, args.trigger, directory, args.force)
            if other:
                print(f"It takes the place of the skill added from {other}, and its phrases.")
            print(f"Added {path}. A running shaula-mcp server sees it after a restart.")
            if known and here(known):
                scanned = known["scanned"].get("path") if isinstance(known.get("scanned"), dict) else None
                folder = scanned or os.path.dirname(here(known))
                quoted = safety.for_shell(folder)
                print("Its files are gone. Add the skill again from where it is now." if not os.path.exists(folder)
                      else f"Its files were not scanned again. To have them scanned: shaula-add {quoted}" if quoted
                      # No command: a shell could act on something in this folder's name.
                      else f"Its files were not scanned again. To have them scanned, add this folder again: {safety.printable(folder)}")
        else:
            parser.error("give a SOURCE, --list, --missing or --remove NAME")
    except (ValueError, OSError) as exc:
        sys.exit(safety.message(exc))


if __name__ == "__main__":
    main()
