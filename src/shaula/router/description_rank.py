"""Description vector sidecar bound to the E5 model and exact row text/order."""
import hashlib
import math
import struct
from collections import Counter
from pathlib import Path

import numpy as np

MODEL = "intfloat/multilingual-e5-base"
DESCRIPTION_WEIGHT = 0.55
LEXICAL_BONUS = 0.025


def passage(row):
    return f'{row["name"]}: {row.get("description") or ""}'.strip()


def vector_path(directory, texts):
    digest = hashlib.sha256((MODEL + "/passage-v1").encode())
    for text in texts:
        raw = text.encode("utf8")
        digest.update(struct.pack("<I", len(raw)))
        digest.update(raw)
    return Path(directory) / f"description-{digest.hexdigest()}.npy"


def open_vectors(directory, metadata, model):
    if model != MODEL:
        raise ValueError(f"Description ranking requires {MODEL}")
    path = vector_path(directory, (passage(m) for m in metadata))
    if not path.exists():
        raise FileNotFoundError(f"No matching description index: {path}. Run prepare_description_vectors.py first.")
    vectors = np.load(path, mmap_mode="r", allow_pickle=False)
    if vectors.shape != (len(metadata), 768) or vectors.dtype != np.float16:
        raise ValueError("Invalid description vector shape or dtype")
    return vectors


def reorder(union, semantic, description, lexical, expansion=(), pinned=()):
    """Compare actual similarities for every row; missing a channel is not a veto."""
    best_rank = {}
    for channel in (lexical, expansion):
        for rank, idx in enumerate(channel, 1):
            best_rank[idx] = min(rank, best_rank.get(idx, rank))
    values = {}
    for idx, desc in zip(union, description, strict=True):
        bonus = LEXICAL_BONUS / best_rank[idx]**0.5 if idx in best_rank else 0.
        values[idx] = DESCRIPTION_WEIGHT*desc + (1-DESCRIPTION_WEIGHT)*semantic[idx] + bonus
    # The previous fusion order breaks exact ties without losing source identity.
    return sorted(union, key=lambda idx: (idx in pinned, values[idx]), reverse=True)


def evidence_order(union, semantic, descriptions, query, metadata, pinned):
    """Disambiguate close matches using descriptions and distinctive words in this pool."""
    from .lexical import terms

    wanted = set(terms(query))
    matches = []
    frequency = Counter()
    for idx in union:
        meta = metadata[idx]
        name = wanted.intersection(terms(meta["name"]))
        desc = wanted.intersection(terms(meta.get("description") or ""))
        frequency.update(name | desc)
        matches.append((name,desc))
    weights = {word: math.log1p(len(union)/count) for word,count in frequency.items()}
    scale = sum(weights.values()) or 1.0
    scores = {}
    for idx, value, (name, desc) in zip(union, descriptions, matches, strict=True):
        overlap = (sum(weights[w] for w in name) + .65*sum(weights[w] for w in desc-name))/scale
        scores[idx] = .88*semantic[idx] + .12*float(value) + .03*overlap
    return sorted(union, key=lambda idx:(idx in pinned,scores[idx]), reverse=True)
