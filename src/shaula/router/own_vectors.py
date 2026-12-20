"""Vectors of the user's own skills, kept between runs.

A skill that is in no index (added with shaula-add, or found installed on the machine) is encoded
when the router starts. That is a minute for a few hundred skills, at every start, so the vectors
are kept in one file under ~/.shaula/cache, named by the model and looked up by the text they
were made from. Only vectors used in this run are written back: a skill that was removed or
reworded drops out of the file.
"""
import hashlib
import os
import struct
import sys
from pathlib import Path

import numpy as np

CACHE_DIR = Path.home() / ".shaula" / "cache"
BATCH = 64


def _key(texts):
    digest = hashlib.sha256()
    for text in texts:
        raw = text.encode("utf8")
        digest.update(struct.pack("<I", len(raw)))
        digest.update(raw)
    return "v" + digest.hexdigest()


def _file(model_name, directory):
    return Path(directory or CACHE_DIR) / ("own-" + hashlib.sha256(model_name.encode()).hexdigest()[:16] + ".npz")


def encode(skills, encode_texts, model_name, directory=None):
    """One array per skill, a row for each of its texts. `skills` is a list of text lists and
    encode_texts turns a list of texts into an array with a row for each."""
    path = _file(model_name, directory or os.environ.get("SHAULA_CACHE_DIR"))
    kept = {}
    try:
        with np.load(path, allow_pickle=False) as saved:
            kept = {name: saved[name] for name in saved.files}
    except (OSError, ValueError, EOFError):
        pass                                  # no file yet, or a damaged one: encode again
    keys = [_key(texts) for texts in skills]
    missing = {key: texts for key, texts in zip(keys, skills)
               if key not in kept or len(kept[key]) != len(texts)}
    if missing:
        flat = [text for texts in missing.values() for text in texts]
        if len(flat) > BATCH:
            print(f"Reading {len(missing)} skills found on this machine for the first time...", file=sys.stderr)
        vectors = np.concatenate([encode_texts(flat[start:start + BATCH]) for start in range(0, len(flat), BATCH)])
        start = 0
        for key, texts in missing.items():
            kept[key] = vectors[start:start + len(texts)]
            start += len(texts)
    used = {key: kept[key] for key in keys}
    if missing or len(used) != len(kept):
        _save(path, used)
    return [used[key] for key in keys]


def _save(path, arrays):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(f"{path.stem}.{os.getpid()}.tmp.npz")
        np.savez(temp, **arrays)
        os.replace(temp, path)
    except OSError:
        pass                                  # the cache is a convenience: search works without it
