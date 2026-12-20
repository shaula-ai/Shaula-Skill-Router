"""Prepare an E5 row-aligned sidecar for the full desktop cache or a normal index."""
import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

import numpy as np

from full_catalog_vectors import encode_texts, manifests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"src/shaula/router"))
from description_rank import MODEL, passage, vector_path


def main(root, directory):
    rows = manifests(root) if root else json.loads((directory/"cli_meta.json").read_text(encoding="utf8"))
    texts = [passage(m) for m in rows]
    target = vector_path(directory, texts)
    if target.exists():
        print("Already prepared:", target)
        return
    old_ids = {}
    if root:
        checkpoint = json.loads((directory/"progress.json").read_text())
        assert checkpoint["model"] == MODEL and checkpoint["done"] == checkpoint["total"]
        with (directory/"texts.jsonl").open(encoding="utf8") as f:
            old_ids = {json.loads(s):i for i,s in enumerate(f)}
        old = np.load(directory/"vectors.npy", mmap_mode="r")
        assert len(old) == len(old_ids) == checkpoint["done"]
    missing = sorted(set(texts)-old_ids.keys(), key=lambda s:(len(s),s))
    print("Rows", len(texts), "new unique descriptions",len(missing),flush=True)
    if missing:
        staging = directory/("description-work-"+target.stem[-64:])
        encode_texts(missing, staging)
        new = np.load(staging/"vectors.npy",mmap_mode="r")
    new_ids = {t:i for i,t in enumerate(missing)}
    with tempfile.NamedTemporaryFile(dir=directory,delete=False,suffix=".tmp") as f:
        tmp = Path(f.name)
    try:
        mat = np.lib.format.open_memmap(tmp, mode="w+", dtype=np.float16,shape=(len(texts),768))
        for i,text in enumerate(texts):
            mat[i] = old[old_ids[text]] if text in old_ids else new[new_ids[text]]
        mat.flush()
        del mat
        os.replace(tmp,target)
    finally:
        tmp.unlink(missing_ok=True)
    print("Prepared:",target,flush=True)


if __name__=="__main__":
    ap=argparse.ArgumentParser()
    ap.add_argument("directory",type=Path)
    ap.add_argument("--catalog",type=Path)
    a=ap.parse_args()
    main(a.catalog,a.directory)
