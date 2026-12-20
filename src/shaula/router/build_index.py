"""
build_index.py — Build FAISS indices from CLI manifest files.

Reads manifest.json files under a directory tree, encodes them with
multilingual-e5-base, and writes three FAISS index files:

  cli_index.faiss     — one vector per CLI (mean of intent_triggers)
  trigger_index.faiss — one vector per trigger (MaxSim re-ranking)
  example_index.faiss — one vector per example query (Path A/B split)
  lexical.sqlite      — keyword index over name, description and trigger phrases

A manifest with "annotated": false carries trigger phrases that were extracted
automatically rather than written by a person. Those still shape the CLI vector and
are searchable as keywords, but they are left out of trigger_index: one generic
fragment among hundreds of thousands otherwise outranks hand-written evidence.

Usage:
    python -m shaula.router.build_index --manifest-dir ./manifests
    python -m shaula.router.build_index --manifest-dir ./manifests --output-dir ./indices
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

import faiss
import numpy as np

if TYPE_CHECKING:   # imported in main(): the router borrows _encode_passages with the compressed model, without it
    from sentence_transformers import SentenceTransformer

PASSAGE_PREFIX = "passage: "
DEFAULT_MODEL = "intfloat/multilingual-e5-base"
DEFAULT_OUTPUT_DIR = Path.home() / ".shaula" / "indices"

# Models that use prompt_name kwarg instead of a text prefix
_QWEN_MODELS = {"Qwen/Qwen3-Embedding", "Qwen/Qwen3-Embedding-0.6B"}


def load_manifests(manifest_dir: Path) -> list[dict]:
    manifests = []
    skipped = 0

    for manifest_file in sorted(manifest_dir.rglob("manifest.json")):
        try:
            with open(manifest_file, encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError) as e:
            print(f"  SKIP (read error): {manifest_file} — {e}", file=sys.stderr)
            skipped += 1
            continue

        if not data.get("intent_triggers"):
            print(f"  SKIP (no intent_triggers): {manifest_file.parent.name}", file=sys.stderr)
            skipped += 1
            continue

        manifests.append(data)

    if skipped:
        print(f"  Skipped {skipped} manifest(s) with errors.", file=sys.stderr)

    return manifests


def _encode_passages(model: SentenceTransformer, texts: list[str], model_name: str, **kwargs) -> "np.ndarray":
    """Encode passage texts, using prompt_name for Qwen models."""
    if model_name in _QWEN_MODELS:
        # Strip the "passage: " prefix we added — Qwen uses prompt_name="document"
        clean = [t.removeprefix(PASSAGE_PREFIX) for t in texts]
        return model.encode(clean, prompt_name="document", **kwargs)
    return model.encode(texts, **kwargs)


def build_indices(
    manifests: list[dict],
    model: SentenceTransformer,
    model_name: str = DEFAULT_MODEL,
) -> tuple[faiss.Index, list, faiss.Index, list, faiss.Index, list, int]:
    cli_meta: list[dict] = []
    trigger_meta: list[dict] = []
    example_meta: list[dict] = []

    cli_texts: list[str] = []
    cli_bounds: list[tuple[int, int]] = []
    evidence_rows: list[int] = []
    example_texts: list[str] = []

    for cli_row, m in enumerate(manifests):
        triggers = m.get("intent_triggers", [])

        start = len(cli_texts)
        cli_texts.extend([PASSAGE_PREFIX + t for t in triggers])
        cli_bounds.append((start, len(cli_texts)))

        if m.get("annotated") is not False:
            evidence_rows.extend(range(start, len(cli_texts)))
            for t in triggers:
                trigger_meta.append({"cli_row": cli_row, "cli_name": m["name"], "trigger": t})

        for ex in m.get("examples", []):
            q = ex.get("query", ex.get("intent", ""))
            if q:
                example_texts.append(PASSAGE_PREFIX + q)
                example_meta.append({
                    "cli_row": cli_row,
                    "cli_name": m["name"],
                    "query": q,
                    "params": ex.get("params", {}),
                })

        cli_meta.append({
            "name": m["name"],
            "description": m.get("description", ""),
            "category": m.get("category", ""),
            "params_schema": m.get("input_schema", m.get("parameters", {})),
            "triggers": list(triggers),
        })
        if m.get("source"):
            cli_meta[-1]["source"] = m["source"]

    print(f"  Encoding {len(cli_texts)} trigger texts for cli_index...")
    t0 = time.perf_counter()
    all_trigger_vecs = _encode_passages(
        model, cli_texts, model_name,
        batch_size=64, show_progress_bar=True, normalize_embeddings=True,
    ).astype("float32")
    print(f"  Done ({time.perf_counter() - t0:.1f}s)")

    # Mean-pool triggers → one vector per CLI, then re-normalise
    dim = all_trigger_vecs.shape[1]
    cli_vecs = np.zeros((len(manifests), dim), dtype="float32")
    for i, (s, e) in enumerate(cli_bounds):
        cli_vecs[i] = all_trigger_vecs[s:e].mean(axis=0)
    norms = np.linalg.norm(cli_vecs, axis=1, keepdims=True)
    cli_vecs /= np.maximum(norms, 1e-9)

    print(f"  Encoding {len(example_texts)} example queries...")
    t0 = time.perf_counter()
    example_vecs = _encode_passages(
        model, example_texts, model_name,
        batch_size=64, show_progress_bar=True, normalize_embeddings=True,
    ).astype("float32")
    print(f"  Done ({time.perf_counter() - t0:.1f}s)")

    # FAISS IndexFlatIP — inner product == cosine on normalised vectors
    cli_index = faiss.IndexFlatIP(dim)
    cli_index.add(cli_vecs)

    trigger_index = faiss.IndexFlatIP(dim)
    trigger_index.add(all_trigger_vecs[evidence_rows])

    example_index = faiss.IndexFlatIP(dim)
    if example_texts:   # an index of MCP servers has no example calls
        example_index.add(example_vecs)

    return cli_index, cli_meta, trigger_index, trigger_meta, example_index, example_meta, dim


def write_indices(output_dir: Path, cli_index, cli_meta, trigger_index, trigger_meta,
                  example_index, example_meta, **info) -> None:
    """Write one index directory in the layout SkillRouter loads."""
    from .lexical import FILE_NAME, LexicalIndex

    output_dir.mkdir(parents=True, exist_ok=True)
    for name, index, meta in (("cli", cli_index, cli_meta), ("trigger", trigger_index, trigger_meta),
                              ("example", example_index, example_meta)):
        faiss.write_index(index, str(output_dir / f"{name}_index.faiss"))
        with open(output_dir / f"{name}_meta.json", "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False)
    LexicalIndex.save(cli_meta, output_dir / FILE_NAME)
    model_info = {
        **info,
        "vector_dim": cli_index.d,
        "cli_count": len(cli_meta),
        "trigger_count": len(trigger_meta),
        "example_count": len(example_meta),
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    with open(output_dir / "model_info.json", "w", encoding="utf-8") as f:
        json.dump(model_info, f, indent=2)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Build FAISS indices for Shaula Skill Router.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python -m shaula.router.build_index --manifest-dir ./manifests
  python -m shaula.router.build_index --manifest-dir ./manifests --output-dir ./my_indices
  shaula-build-index --manifest-dir ./manifests
        """,
    )
    parser.add_argument(
        "--manifest-dir",
        required=True,
        type=Path,
        help="Root directory containing manifest.json files (searched recursively).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help=f"Directory to write .faiss and .json files (default: {DEFAULT_OUTPUT_DIR}).",
    )
    parser.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help=f"Sentence-Transformers model ID (default: {DEFAULT_MODEL}).",
    )
    args = parser.parse_args(argv)

    manifest_dir: Path = args.manifest_dir
    output_dir: Path = args.output_dir

    if not manifest_dir.is_dir():
        print(f"Error: --manifest-dir '{manifest_dir}' does not exist.", file=sys.stderr)
        sys.exit(1)

    output_dir.mkdir(parents=True, exist_ok=True)

    print(f"Loading manifests from: {manifest_dir}")
    manifests = load_manifests(manifest_dir)
    if not manifests:
        print("Error: No valid manifests found.", file=sys.stderr)
        sys.exit(1)
    print(f"  Loaded {len(manifests)} manifests\n")

    print(f"Loading model: {args.model}")
    t0 = time.perf_counter()
    from sentence_transformers import SentenceTransformer

    model = SentenceTransformer(args.model)
    print(f"  Done ({time.perf_counter() - t0:.1f}s)\n")

    cli_idx, cli_meta, trig_idx, trig_meta, ex_idx, ex_meta, dim = build_indices(
        manifests, model, model_name=args.model
    )

    print(f"\nWriting indices to: {output_dir}")
    write_indices(output_dir, cli_idx, cli_meta, trig_idx, trig_meta, ex_idx, ex_meta,
                  model=args.model, manifest_dir=str(manifest_dir.resolve()))

    print(f"\nDone.")
    print(f"  CLIs:     {len(cli_meta)}  ({dim}d vectors)")
    print(f"  Triggers: {len(trig_meta)}")
    print(f"  Examples: {len(ex_meta)}")
    print(f"  Output:   {output_dir}")


if __name__ == "__main__":
    main()
