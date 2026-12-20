"""Write safety reviews into an index folder, in place.

Usage: python apply_safety.py INDEX VERDICTS.json

VERDICTS.json maps a row id of INDEX to its review ({"tier", "basis", "why", "commit", ...}).
Each listed skill takes its entry as "safety"; a skill without an entry keeps what it had.
Search hides `danger` unless asked and never returns `malicious`, so run this before an index
is served to anyone. The metadata as it was is kept beside it as cli_meta.before-safety.json.
"""
import json
import sys
from collections import Counter
from pathlib import Path

TIERS = {"no_finding", "unreviewed", "caution", "danger", "malicious"}


def main(index, verdicts):
    index = Path(index)
    meta = json.loads((index / "cli_meta.json").read_text(encoding="utf8"))
    verdicts = json.loads(Path(verdicts).read_text(encoding="utf8"))
    for row, entry in verdicts.items():
        if not 0 <= int(row) < len(meta) or entry.get("tier") not in TIERS:
            sys.exit(f"Row {row}: not a row of this index, or an unknown tier {entry.get('tier')!r}")
    backup = index / "cli_meta.before-safety.json"
    if not backup.exists():
        (index / "cli_meta.json").replace(backup)
    for row, entry in verdicts.items():
        meta[int(row)]["safety"] = entry
    (index / "cli_meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf8")
    print(f"{len(verdicts)} of {len(meta)} skills given a safety entry:",
          dict(Counter(m["safety"]["tier"] if m.get("safety") else "none" for m in meta).most_common()))


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(*sys.argv[1:])
