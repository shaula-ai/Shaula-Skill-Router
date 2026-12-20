"""Add written trigger phrases to an index folder, without re-encoding the rest of it.

TRIGGERS holds JSONL lines {"repo", "path", "triggers": [...]} naming skills by their source, so
the same file can be applied again after the catalog is exported anew. Each named skill gets the
phrases as keywords and as per-phrase evidence, and its row vector becomes their mean: the same
treatment build_index.py gives a hand-annotated manifest. A skill that already has hand-written
phrases keeps them and gains the new ones. Leaving those 500 out made them lose to the newly
written skills (original zh top-8 491 -> 434); adding to them gave 495.

With --keep-row-vectors the phrases are added as keywords and evidence only, and each skill keeps
the row vector it had: for phrases in a different register (a complaint, not a request) whose
mean would pull the row away from how the skill is usually asked for.

Usage: python apply_triggers.py INDEX OUT TRIGGERS [TRIGGERS ...] [--keep-row-vectors]
"""
import argparse
import json
import shutil
import sys
from pathlib import Path

import faiss
import numpy as np

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
from shaula.router import unlisted  # noqa: E402
from shaula.router.build_index import DEFAULT_MODEL, PASSAGE_PREFIX, write_indices  # noqa: E402


def main(index, out, files, keep_row_vectors=False):
    load = lambda name: json.loads((index / name).read_text(encoding="utf8"))
    cli_meta, trigger_meta, example_meta = load("cli_meta.json"), load("trigger_meta.json"), load("example_meta.json")
    info = load("model_info.json")
    assert info["model"] == DEFAULT_MODEL
    rows = {(m["source"]["repo"], m["source"]["path"]): row for row, m in enumerate(cli_meta) if m.get("source")}
    curated = {}
    for position, t in enumerate(trigger_meta):
        curated.setdefault(t["cli_row"], []).append(position)
    written, unknown = {}, 0
    for file in files:
        for line in file.read_text(encoding="utf8").splitlines():
            if line.strip():
                item = json.loads(line)
                row = rows.get((item["repo"], item["path"]))
                phrases = [t.strip() for t in item["triggers"] if isinstance(t, str) and t.strip()]
                if row is None or not phrases:
                    unknown += 1
                else:
                    written[row] = phrases
    from sentence_transformers import SentenceTransformer

    model = SentenceTransformer(DEFAULT_MODEL)
    order = sorted(written)
    texts = [PASSAGE_PREFIX + t for row in order for t in written[row]]
    vectors = model.encode(texts, batch_size=64, normalize_embeddings=True, show_progress_bar=False).astype("float32")

    cli_index = faiss.read_index(str(index / "cli_index.faiss"))
    row_vectors = cli_index.reconstruct_n(0, cli_index.ntotal)
    trigger_index = faiss.read_index(str(index / "trigger_index.faiss"))
    start = 0
    for row in order:
        end = start + len(written[row])
        own = [trigger_index.reconstruct(position) for position in curated.get(row, ())]
        mean = np.concatenate([np.array(own).reshape(-1, vectors.shape[1]), vectors[start:end]]).mean(axis=0)
        if not keep_row_vectors:
            row_vectors[row] = mean / max(np.linalg.norm(mean), 1e-9)
        cli_meta[row]["triggers"] = (cli_meta[row]["triggers"] if row in curated else []) + written[row]
        trigger_meta.extend({"cli_row": row, "cli_name": cli_meta[row]["name"], "trigger": t} for t in written[row])
        start = end
    trigger_index.add(vectors)
    cli_index = faiss.IndexFlatIP(row_vectors.shape[1])
    cli_index.add(row_vectors)
    write_indices(out, cli_index, cli_meta, trigger_index, trigger_meta,
                  faiss.read_index(str(index / "example_index.faiss")), example_meta,
                  model=DEFAULT_MODEL, catalog=info.get("catalog"), written_trigger_rows=len(order))
    if out.resolve() != index.resolve():   # neither depends on trigger phrases
        for extra in [*index.glob("description-*.npy"), index / unlisted.FILE_NAME]:
            if extra.exists():
                shutil.copyfile(extra, out / extra.name)
    print(json.dumps(dict(rows_given_triggers=len(order), phrases=len(texts), skipped=unknown, out=str(out))))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("index", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("triggers", type=Path, nargs="+")
    ap.add_argument("--keep-row-vectors", action="store_true")
    args = ap.parse_args()
    main(args.index, args.out, args.triggers, args.keep_row_vectors)
