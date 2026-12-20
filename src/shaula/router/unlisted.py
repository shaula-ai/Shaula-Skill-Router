"""Skills left out of an index (copies of a listed skill, or too thin to match), kept findable
by name so a user can still pick one."""
import json
import sqlite3
from pathlib import Path


FILE_NAME = "unlisted.sqlite"
THIN = 80      # characters of description below which a skill cannot be matched reliably
COPY = 0.94    # description similarity at which two skills of one name are the same skill


def select(rows, vectors, copy=COPY):
    """Decide which catalog rows are listed.

    rows: (name, description, annotated, stars) per catalog row. Returns keep (bool per row)
    and dropped: {row: (reason, original row or None)}. Hand-annotated rows always stay.
    Copies: same name and near-identical description; the most-starred one is listed.
    """
    import numpy as np    # only an index build comes here; searching needs no numpy from this file

    dropped, groups = {}, {}
    for row, (name, description, annotated, stars) in enumerate(rows):
        if not annotated and len(description.strip()) < THIN:
            dropped[row] = ("thin", None)
        else:
            groups.setdefault(name.casefold(), []).append(row)
    for members in groups.values():
        if len(members) < 2 or vectors is None:
            continue
        members.sort(key=lambda r: (not rows[r][2], -(rows[r][3] or 0), r))
        originals = [members[0]]
        for row in members[1:]:
            sims = np.asarray(vectors[sorted(originals)], dtype="float32") @ np.asarray(vectors[row], dtype="float32")
            best = int(np.argmax(sims))
            if sims[best] >= copy and not rows[row][2]:
                dropped[row] = ("copy", sorted(originals)[best])
            else:
                originals.append(row)
    keep = np.ones(len(rows), dtype=bool)
    keep[list(dropped)] = False
    return keep, dropped


def save(path, rows):
    """rows: (metadata, reason, listed row of the original or None)."""
    path = Path(path)
    path.unlink(missing_ok=True)
    db = sqlite3.connect(path)
    try:
        with db:
            db.execute("CREATE TABLE unlisted(name TEXT, url TEXT, reason TEXT, listed INTEGER, meta TEXT)")
            db.executemany("INSERT INTO unlisted VALUES(?,?,?,?,?)", (
                (m["name"].casefold(), (m.get("source") or {}).get("raw_url"), reason, listed,
                 json.dumps(m, ensure_ascii=False)) for m, reason, listed in rows))
            db.execute("CREATE INDEX by_name ON unlisted(name)")
            db.execute("CREATE INDEX by_url ON unlisted(url)")
    finally:
        db.close()


def find(index_dir, *, name=None, url=None):
    """[(metadata, reason, listed row)] for a skill name or a SKILL.md URL; [] without the file."""
    path = Path(index_dir or "") / FILE_NAME
    if index_dir is None or not path.exists():
        return []
    db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        column, value = ("name", name.casefold()) if url is None else ("url", url)
        return [(json.loads(meta), reason, listed) for meta, reason, listed in db.execute(
            f"SELECT meta,reason,listed FROM unlisted WHERE {column}=? ORDER BY rowid", (value,))]
    finally:
        db.close()
