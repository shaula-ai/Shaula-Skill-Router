"""Skill directories outside the index. Off unless the user turns them on:

    shaula-mcp --external       adds the tools search_external and check_skill

A search sends its keywords, and nothing else, to skills.sh, the public directory behind
`npx skills find`. What comes back was not reviewed here: the caller marks each result the index
also holds with its review, and the rest are checked one at a time with remote.check.

skills_sh_audits asks skills.sh for the security audits its partners (Gen Agent Trust Hub,
Socket, Snyk and others) ran on one skill; only the repository and the skill's name are sent.
"""
import json
import urllib.error
import urllib.parse
import urllib.request

SKILLS_SH = "https://skills.sh/api/search"
SKILLS_SH_AUDIT = "https://skills.sh/api/v1/skills/audit/"
AUDIT_STATUS = ("pass", "warn", "fail")


def _clean(value, limit=80):
    """One short printable line: these strings are written by strangers and read by an agent."""
    return " ".join("".join(ch for ch in str(value or "") if ch.isprintable()).split())[:limit]


def skills_sh(keywords, owner="", limit=10, timeout=15, urlopen=urllib.request.urlopen):
    """Skills on skills.sh matching every keyword: name, source (owner/repo for a GitHub
    repository) and installs. Raises ValueError when the directory cannot answer."""
    keywords = " ".join(keywords.split())[:120]
    if not keywords:
        raise ValueError("Give one to four keywords")
    query = {"q": keywords, **({"owner": owner.strip()} if owner.strip() else {})}
    try:
        with urlopen(f"{SKILLS_SH}?{urllib.parse.urlencode(query)}", timeout=timeout) as reply:
            found = json.loads(reply.read(1 << 20)).get("skills") or []
    except (OSError, ValueError, AttributeError) as exc:
        raise ValueError(f"skills.sh did not answer: {exc}") from None
    results = []
    for item in found[:limit] if isinstance(found, list) else ():
        if not isinstance(item, dict):
            continue
        name, source = _clean(item.get("skillId") or item.get("name")), _clean(item.get("source"))
        if not name or not source:
            continue
        entry = {"name": name, "source": source}
        if isinstance(item.get("installs"), int):
            entry["installs"] = item["installs"]
        results.append(entry)
    return results


def skills_sh_audits(source, skill, timeout=15, urlopen=urllib.request.urlopen):
    """The audits skills.sh holds for one skill, one entry per partner: provider, status (pass,
    warn or fail), risk when the partner gives one, audited_at and a one-line summary. An empty
    list when no partner has audited it. Raises ValueError when skills.sh cannot answer."""
    source, skill = (source or "").strip().strip("/"), (skill or "").strip()
    if source.count("/") != 1 or not skill:
        raise ValueError("Give the repository as owner/repo and the skill's name")
    url = SKILLS_SH_AUDIT + "/".join(urllib.parse.quote(part, safe="") for part in (*source.split("/"), skill))
    try:
        with urlopen(url, timeout=timeout) as reply:
            found = json.loads(reply.read(1 << 20)).get("audits") or []
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return []
        raise ValueError(f"skills.sh did not answer: {exc}") from None
    except (OSError, ValueError, AttributeError) as exc:
        raise ValueError(f"skills.sh did not answer: {exc}") from None
    audits = []
    for item in found if isinstance(found, list) else ():
        if not isinstance(item, dict) or item.get("status") not in AUDIT_STATUS:
            continue
        entry = {"provider": _clean(item.get("provider"), 40), "status": item["status"]}
        if item.get("riskLevel"):
            entry["risk"] = _clean(item["riskLevel"], 12)
        if item.get("auditedAt"):
            entry["audited_at"] = _clean(item["auditedAt"], 10)
        if item.get("summary"):
            entry["summary"] = _clean(item["summary"], 200)
        audits.append(entry)
    return audits


def audit_brief(audits):
    """What an index keeps of the audits: who, the verdict and the date, no partner's text."""
    return [{key: a[key] for key in ("provider", "status", "risk", "audited_at") if key in a} for a in audits]

