"""Cut an index folder down to chosen skills, keeping their vectors and phrases as they are.

ROWS is a JSON list of row ids of INDEX. The output holds those skills in that order, with their
trigger phrases, examples and description vectors renumbered to match, and nothing about any
other skill: no unlisted copies, and no local paths in model_info.json. Used to build the
starter index from the full catalog, so both rank a skill the same way.

Usage: python subset_index.py INDEX OUT ROWS.json [--safety VERDICTS.json]

VERDICTS.json maps a row id of INDEX to its safety review ({"tier", "basis", "why", ...}); each
chosen skill carries its entry as "safety", which search uses to hide or explain risky skills.
"""
import argparse
import json
import sys
from pathlib import Path

import faiss
import numpy as np

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
from shaula.router.build_index import write_indices  # noqa: E402
from shaula.router.description_rank import passage, vector_path  # noqa: E402


def subset(index, keep, rows):
    """(new index, new metadata) holding only the entries whose cli_row is kept, renumbered."""
    positions = [p for p, m in enumerate(rows) if m.get("cli_row") in keep]
    meta = [{**rows[p], "cli_row": keep[rows[p]["cli_row"]]} for p in positions]
    out = faiss.IndexFlatIP(index.d)
    if positions:
        out.add(np.stack([index.reconstruct(p) for p in positions]))
    return out, meta


def main(index, out, chosen, safety=None):
    load = lambda name: json.loads((index / name).read_text(encoding="utf8"))
    cli_meta, info = load("cli_meta.json"), load("model_info.json")
    if len(set(chosen)) != len(chosen) or not all(type(r) is int and 0 <= r < len(cli_meta) for r in chosen):
        sys.exit("ROWS must be distinct row ids of INDEX")
    if safety is not None and not all(str(r) in safety for r in chosen):
        sys.exit("VERDICTS has no entry for some chosen rows")
    keep = {row: n for n, row in enumerate(chosen)}
    cli_index = faiss.read_index(str(index / "cli_index.faiss"))
    rows = faiss.IndexFlatIP(cli_index.d)
    rows.add(np.stack([cli_index.reconstruct(r) for r in chosen]))
    meta = [cli_meta[r] if safety is None else {**cli_meta[r], "safety": safety[str(r)]} for r in chosen]
    trigger_index, trigger_meta = subset(faiss.read_index(str(index / "trigger_index.faiss")), keep,
                                         load("trigger_meta.json"))
    example_index, example_meta = subset(faiss.read_index(str(index / "example_index.faiss")), keep,
                                         load("example_meta.json"))
    write_indices(out, rows, meta, trigger_index, trigger_meta, example_index, example_meta,
                  model=info["model"], subset_of=info.get("cli_count"),
                  written_trigger_rows=len({m["cli_row"] for m in trigger_meta}))
    sources = list(index.glob("description-*.npy"))
    if sources:
        full = np.load(sources[0], mmap_mode="r", allow_pickle=False)
        np.save(vector_path(out, (passage(m) for m in meta)), np.asarray(full[chosen], dtype=np.float16))
    print(json.dumps(dict(skills=len(meta), phrases=len(trigger_meta), examples=len(example_meta),
                          description_vectors=bool(sources), out=str(out))))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("index", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("rows", type=Path)
    ap.add_argument("--safety", type=Path, help="JSON mapping row ids to safety reviews")
    args = ap.parse_args()
    main(args.index, args.out, json.loads(args.rows.read_text(encoding="utf8")),
         json.loads(args.safety.read_text(encoding="utf8")) if args.safety else None)
