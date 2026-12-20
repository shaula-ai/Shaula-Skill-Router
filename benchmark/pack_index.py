"""Pack an index folder into one archive for shaula-get-index, and print its checksum.

Usage: python pack_index.py INDEX OUT.zip

Only the files an index is made of are packed. It refuses an index whose metadata names a local
path, or whose skills carry no safety entry: such an index should not be handed to anyone.
Publish the printed SHA-256 with the archive; shaula-get-index installs nothing without it.
"""
import json
import re
import sys
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
from shaula.router.get_index import FILES, sha256  # noqa: E402

LOCAL_PATH = re.compile(r"[A-Za-z]:[/\\]{1,4}Users[/\\]|\"/home/|\"/Users/")


def main(index, out):
    index, out = Path(index), Path(out)
    meta = json.loads((index / "cli_meta.json").read_text(encoding="utf8"))
    bare = sum(not m.get("safety") for m in meta)
    if bare:
        sys.exit(f"{bare} of {len(meta)} skills have no safety entry; run benchmark/apply_safety.py first")
    files = sorted(p for p in index.iterdir() if p.is_file() and FILES.fullmatch(p.name))
    for path in files:
        if path.suffix == ".json" and LOCAL_PATH.search(path.read_text(encoding="utf8")):
            sys.exit(f"{path.name} names a local path; rebuild the index without it")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as packed:
        for path in files:
            packed.write(path, path.name)
    print(f"{out}  {out.stat().st_size / 1e6:.1f} MB  {len(meta)} skills  {len(files)} files")
    print(f"sha256 {sha256(out)}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(*sys.argv[1:])
