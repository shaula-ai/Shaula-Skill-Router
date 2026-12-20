"""Encode the full desktop corpus offline; checkpoint batches outside the repo."""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path

import numpy as np


def manifests(root):
    with gzip.open(root / "skills_meta/skills_meta/manifests_all.jsonl.gz", "rt", encoding="utf8") as stream:
        for line in stream:
            yield json.loads(line)


def passages(m):
    triggers = [t for t in m["intent_triggers"] if t.strip()]
    fallback = not triggers
    if fallback:
        triggers = [f'{m["name"]}: {m["description"] or ""}'.strip()]
    return triggers, [ex for ex in m["examples"] if ex.get("query")], fallback


def main(root, cache):
    texts = set()
    for m in manifests(root):
        ts, ex, _ = passages(m)
        texts.update(ts)
        texts.update(e["query"] for e in ex)
    texts = sorted(texts, key=lambda t: (len(t), t))
    encode_texts(texts, cache)


def encode_texts(texts, cache):
    import torch
    from transformers import AutoModel, AutoTokenizer

    cache.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(json.dumps(texts, ensure_ascii=False).encode()).hexdigest()
    state = cache / "progress.json"
    name = "intfloat/multilingual-e5-base"
    tok = AutoTokenizer.from_pretrained(name, local_files_only=True)
    device = "cuda" if torch.cuda.is_available() else "cpu"   # a small index is fine on the CPU
    model = AutoModel.from_pretrained(name, local_files_only=True).eval()
    model = model.half().cuda() if device == "cuda" else model
    start = 0
    if state.exists():
        data = json.loads(state.read_text())
        assert data["sha256"] == digest and data["model"] == name
        start = data["done"]
    else:
        with (cache / "texts.jsonl").open("w", encoding="utf8") as out:
            for t in texts:
                out.write(json.dumps(t, ensure_ascii=False) + "\n")
    vecs = np.lib.format.open_memmap(cache / "vectors.npy", mode="r+" if start else "w+",
                                     dtype="float16", shape=(len(texts), 768))
    print("Unique passages:", len(texts), "starting at", start, flush=True)
    with torch.inference_mode():
        for offset in range(start, len(texts), 4096):
            part = texts[offset:offset + 4096]
            tokens = tok(["passage: " + t for t in part], truncation=True, max_length=512)
            pos = 0
            while pos < len(part):
                stop = min(pos + 192, len(part))
                while (stop - pos) * max(map(len, tokens["input_ids"][pos:stop])) > 11000:
                    stop = pos + (stop - pos) // 2
                batch = tok.pad({k: v[pos:stop] for k, v in tokens.items()}, return_tensors="pt").to(device)
                features = model(**batch).last_hidden_state.float()
                mask = batch.attention_mask.unsqueeze(-1)
                means = (features * mask).sum(1) / mask.sum(1)
                vecs[offset+pos:offset+stop] = torch.nn.functional.normalize(means).half().cpu().numpy()
                pos = stop
            vecs.flush()
            tmp = state.with_suffix(".tmp")
            tmp.write_text(json.dumps(dict(sha256=digest, model=name, done=offset+len(part), total=len(texts))))
            os.replace(tmp, state)
            print("Encoded", offset+len(part), "/", len(texts), flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("root", type=Path)
    ap.add_argument("cache", type=Path)
    args = ap.parse_args()
    main(args.root, args.cache)
