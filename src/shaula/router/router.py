"""
router.py — Two-stage CLI routing core (offline, no external API calls)

Stage 1 : Retrieve skills by centroid, individual triggers, examples and explicit names.
Re-rank : Combine cosine evidence and return cli_top_k candidates.
Stage 2 : Find closest example within the winning CLI's example_index
Path A  : example similarity >= threshold → fill template
Path B  : example similarity < threshold → return empty params
          (the agent / caller decides how to fill them)
Clarify : top-1 score too low AND gap too small → return top-3 choices

This module makes no network calls. Param extraction for Path B is
intentionally left to the caller.
"""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np

from .safety import for_shell

# faiss and sentence-transformers take over ten seconds to import, so they are loaded in
# _load(): keyword search and `import shaula.router` stay instant.

# ── Defaults ──────────────────────────────────────────────────────────────────
_DEFAULT_CLI_TOP_K         = 3
_DEFAULT_EXAMPLE_THRESHOLD = 0.85   # >= this → Path A
_DEFAULT_CLARIFY_MIN_SCORE = 0.82   # top-1 below this + small gap → clarify
_DEFAULT_CLARIFY_MIN_GAP   = 0.010  # top1 - top2 gap below this (when low score) → clarify
_DEFAULT_RERANK_ALPHA      = 0.7    # combined = alpha*mean_sim + (1-alpha)*max_sim
_DEFAULT_MODEL             = "intfloat/multilingual-e5-base"
_QUERY_PREFIX              = "query: "
_DESCRIPTION_VOTE          = 0.25   # a full vote costs top-1 accuracy (measured)
_SUPPORT_RANK              = 3      # a channel "supports" a result it ranks this high
# Written phrases read like requests, so a request sits closer to them than to any description.
# A skill that has only its description gets this much back in the meaning channel; without it,
# every skill given phrases pushed equally fitting skills without them out of the top results.
# 0.02 was settled on half of the hard questions and held on the other half (top 8: 51.1% ->
# 52.7%, first place 30.5% -> 33.5%); from 0.05 up, skills with phrases lose more than is gained.
# It orders a hybrid search only: route() reads the same score as a confidence, against fixed
# thresholds, and the reranked methods weigh it against other similarities.
_NO_PHRASE_HANDICAP        = 0.02
_HAN                       = re.compile(r"[\u3400-\u9fff]")
_SCAN_ROWS                 = 16384
_OWN_WORDS                 = 0.5    # what shared words weigh next to meaning, among installed skills (_own_order)

# Per-model query prefix overrides
_MODEL_QUERY_PREFIXES: dict[str, str] = {
    "Qwen/Qwen3-Embedding": "",   # Qwen3 uses prompt_name kwarg, not a text prefix
    "Qwen/Qwen3-Embedding-0.6B": "",
}
# ──────────────────────────────────────────────────────────────────────────────


_BRIEF_CHARS = 110   # one line of a description: enough to tell what a skill is for
# A skill's safety review travels in its metadata as "safety": {"tier", "why", ...}. Tiers:
# no_finding, unreviewed (only the rule scan read it), caution (honest but risky), danger
# (off-purpose or concealed behaviour) and malicious. Malicious skills are never returned;
# dangerous ones only when the caller asks for them, and always with the reason.
_NEVER_SHOWN, _ON_REQUEST = {"malicious"}, {"danger"}
_WITH_REASON = {"caution", "danger", "malicious"}


def _tier(meta: dict) -> str | None:
    return (meta.get("safety") or {}).get("tier")


_COMMIT_IN_URL = re.compile(r"https://raw\.githubusercontent\.com/[^/]+/[^/]+/([0-9a-f]{40})/")


def _source(meta: dict, latest: bool = False) -> dict:
    """A skill's source with its install command pinned to the commit that was indexed and
    checked, so what is installed is what was read. `latest` adds the unpinned command."""
    source = meta["source"]
    repo, install = source.get("repo") or "", source.get("install") or ""
    in_url = _COMMIT_IN_URL.match(source.get("raw_url") or "")
    commit = (meta.get("safety") or {}).get("commit") or (in_url and in_url[1])
    command, _, name = install.partition(" --skill ")
    if name and not for_shell(name.strip('"')):       # it was stored before such names were left out
        source, install, name = {**source, "install": command}, command, ""
    if not (repo and commit and command == f"npx skills add {repo}"):
        return source
    pinned = {**source, "install": f"{command}@{commit}" + (f" --skill {name}" if name else "")}
    return {**pinned, "install_latest": install} if latest else pinned


def _shorten(text: str, limit: int = 300) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _load_model(name: str):
    """What turns text into vectors: the compressed model when SHAULA_ONNX_MODEL names its
    folder (onnx_model.py), else the full one through sentence-transformers."""
    from . import onnx_model

    path = onnx_model.folder(name)
    if path is not None:
        return onnx_model.OnnxModel(path)
    return full_model(name)


def full_model_for_command(name: str, here_first: bool = True):
    """full_model for a command: loaded away from the working folder, a folder of the model's own
    still named from there. here_first=False is for a name read from an index: OWNER/NAME is then
    looked for on the hub first, as the working folder may hold a folder of that name."""
    from .cwd_guard import elsewhere

    folder = str(Path(name).resolve()) if name != _DEFAULT_MODEL and Path(name).exists() else None
    with elsewhere():
        if folder and not here_first and re.fullmatch(r"[\w-][\w.-]*/[\w-][\w.-]*", name):
            try:
                return full_model(name)
            except (OSError, ValueError):
                pass
        return full_model(folder or name)


def full_model(name: str):
    """The model of this name through sentence-transformers."""
    from sentence_transformers import SentenceTransformer

    if name == _DEFAULT_MODEL and Path(name).exists():
        # A folder of this name in the working folder would be loaded in place of the search model.
        # A project can hold one, and sentence-transformers before 6.0 runs the code in it.
        from huggingface_hub import snapshot_download
        try:
            name = snapshot_download(name, local_files_only=True)
        except OSError as exc:
            raise RuntimeError(f"The search model is not downloaded yet, and a folder named {name} here would be loaded "
                               "in its place. Search once from another folder first.") from exc
    try:   # a cached model loads without asking the hub for updates: faster, and offline
        return SentenceTransformer(name, local_files_only=True)
    except OSError:
        return SentenceTransformer(name)


def _reuse_params(example: dict, query: str) -> tuple[dict, list[str]]:
    """Split a matched example's params into those safe to reuse and those to fill in.

    A value quoted in the example's own request (a file name, a number, a URL) was taken from
    that request. Unless the new request quotes it too, it belongs to the example, so the
    param is listed as missing instead of being passed off as the caller's.
    """
    template, params = example.get("query"), example.get("params") or {}
    if not template:   # index built before example text was stored: nothing to compare
        return dict(params), []
    template, query = template.casefold(), query.casefold()

    def borrowed(value) -> bool:
        if isinstance(value, (list, tuple)):
            return any(borrowed(v) for v in value)
        if isinstance(value, dict):
            return any(borrowed(v) for v in value.values())
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            return False
        text = str(value).casefold()
        return bool(text) and text in template and text not in query

    missing = [name for name, value in params.items() if borrowed(value)]
    return {name: value for name, value in params.items() if name not in missing}, missing


def _threads():
    """The threads one search spreads its phrasings over, started on first use."""
    global _THREADS
    if _THREADS is None:
        from concurrent.futures import ThreadPoolExecutor
        _THREADS = ThreadPoolExecutor(max_workers=8, thread_name_prefix="shaula-search")
    return _THREADS


_THREADS = None
_ENCODING = threading.Lock()


def _nearest(vectors, query, depth: int) -> list[int]:
    """Top rows by similarity. A float32 matrix in memory is one product; a float16 memory map
    is scanned in chunks, which keeps memory flat but took about half a second on 170,000 rows."""
    if vectors.dtype == np.float32:
        sims = vectors @ query
    else:
        sims = np.concatenate([vectors[i:i + _SCAN_ROWS].astype("float32") @ query
                               for i in range(0, len(vectors), _SCAN_ROWS)])
    depth = min(depth, len(sims))
    top = np.argpartition(-sims, depth - 1)[:depth]
    return [int(i) for i in top[np.argsort(-sims[top])]]


class SkillRouter:
    """
    Two-stage retrieval router for CLI tool selection.

    Parameters
    ----------
    index_dir : str | Path | None
        Directory containing FAISS indices and metadata JSON files.
        Defaults to ~/.shaula/indices, shared with shaula-build-index.
    model_name : str
        Sentence-Transformers model for encoding queries.
    cli_top_k : int
        Number of ranked CLIs exposed to the caller.
    example_threshold : float
        Cosine similarity cutoff for Path A (template reuse, no LLM).
    clarify_min_score : float
        If top-1 score is below this AND gap is small, return "clarify" action.
    clarify_min_gap : float
        Minimum score gap between top-1 and top-2 to avoid clarify.
    rerank_alpha : float
        Weight of mean_sim vs max_sim in re-ranking formula (ignored when reranker is set).
    reranker : object | None
        Optional Qwen3Reranker (or any object with a .rerank(query, candidates) method).
        When provided, replaces the MaxSim heuristic for Stage 1 re-ranking.
    """

    def __init__(
        self,
        index_dir: str | Path | None = None,
        model_name: str = _DEFAULT_MODEL,
        cli_top_k: int = _DEFAULT_CLI_TOP_K,
        example_threshold: float = _DEFAULT_EXAMPLE_THRESHOLD,
        clarify_min_score: float = _DEFAULT_CLARIFY_MIN_SCORE,
        clarify_min_gap: float = _DEFAULT_CLARIFY_MIN_GAP,
        rerank_alpha: float = _DEFAULT_RERANK_ALPHA,
        reranker: Any = None,
        user_dir: str | Path | None = None,
        pack: str | Path | None = None,
        pack_key: str | None = None,
        own_skills: list[dict] | None = None,
        shared_model: Any = None,
    ) -> None:
        self._pack = Path(pack) if pack else None
        self._pack_key = pack_key
        self._pack_tempdir = None
        self._descriptions = None   # a sealed pack sets this from memory; see _load_sealed
        self._index_dir = Path(index_dir) if index_dir else Path.home() / ".shaula" / "indices"
        self._user_dir = user_dir   # None: ~/.shaula/user-skills, see user_skills.py
        self._own_skills = list(own_skills or ())   # found on this machine, see installed.py
        self._model_name = model_name
        self._cli_top_k = cli_top_k
        self._example_threshold = example_threshold
        self._clarify_min_score = clarify_min_score
        self._clarify_min_gap = clarify_min_gap
        self._rerank_alpha = rerank_alpha
        self._reranker = reranker
        self._shared_model = shared_model   # an index served beside another uses its loaded model

        # Lazy-loaded state
        self._model: SentenceTransformer | None = None
        self._cli_index: faiss.Index | None = None
        self._trigger_index: faiss.Index | None = None
        self._example_index: faiss.Index | None = None
        self._cli_meta: list[dict] = []
        self._trigger_meta: list[dict] = []
        self._example_meta: list[dict] = []

    # ── Lazy loading ──────────────────────────────────────────────────────────

    def _load(self) -> None:
        if self._model is not None:
            return
        try:
            self._load_all()
        except BaseException:     # half loaded is not loaded: the next search says the reason again, or works
            self._model, self._cli_meta = None, []
            raise

    def _load_all(self) -> None:
        if self._pack is not None:
            self._load_sealed()
            return

        idx = self._index_dir
        own_only = self._own_skills_only()

        import faiss

        self._model = self._shared_model if self._shared_model is not None else _load_model(self._model_name)
        if own_only:   # no index: search the skills the user added, and nothing else
            dim = self._model.get_sentence_embedding_dimension()
            self._cli_index, self._example_index = faiss.IndexFlatIP(dim), faiss.IndexFlatIP(dim)
            self._cli_meta, self._example_meta = [], []
            self._add_user_skills()
            self._user_vectors = self._encode_own(self._cli_meta)
            self._prepare_names()
            return
        self._cli_index = faiss.read_index(str(idx / "cli_index.faiss"))
        self._example_index = faiss.read_index(str(idx / "example_index.faiss"))

        trigger_path = idx / "trigger_index.faiss"
        if trigger_path.exists():
            self._trigger_index = faiss.read_index(str(trigger_path))

        with open(idx / "cli_meta.json", encoding="utf-8") as f:
            self._cli_meta = json.load(f)
        with open(idx / "example_meta.json", encoding="utf-8") as f:
            self._example_meta = json.load(f)

        trigger_meta_path = idx / "trigger_meta.json"
        if trigger_meta_path.exists():
            with open(trigger_meta_path, encoding="utf-8") as f:
                self._trigger_meta = json.load(f)
        self._add_user_skills()
        self._user_vectors = self._encode_own(self._cli_meta[self._listed:])
        self._prepare_names()

    def _load_sealed(self) -> None:
        """Open an encrypted .spx: the vectors are decrypted into memory and never written to
        disk; only the two SQLite side files go to a temporary folder deleted when we exit."""
        import io

        import faiss

        from . import pack as _pack

        if self._pack_key is None:
            self._pack_key = _pack.read_key(None, None)
        sources = _pack.open_pack(self._pack, self._pack_key)

        self._model = _load_model(self._model_name)

        def deserialize(name):
            return faiss.deserialize_index(np.frombuffer(sources.pop(name), dtype="uint8"))

        self._cli_index = deserialize("cli_index.faiss")
        self._example_index = deserialize("example_index.faiss")
        if "trigger_index.faiss" in sources:
            self._trigger_index = deserialize("trigger_index.faiss")
        self._cli_meta = json.loads(sources.pop("cli_meta.json"))
        self._example_meta = json.loads(sources.pop("example_meta.json"))
        if "trigger_meta.json" in sources:
            self._trigger_meta = json.loads(sources.pop("trigger_meta.json"))

        description = next((n for n in sources if n.startswith("description-") and n.endswith(".npy")), None)
        if description is not None:
            array = np.load(io.BytesIO(sources.pop(description)), allow_pickle=False)
            self._descriptions = np.asarray(array, dtype="float32")
        else:
            self._descriptions = False   # no description channel in this pack

        # Nothing is left parseable on disk. The keyword index is rebuilt in memory from the
        # metadata (see _lexical), and the unlisted side file -- which SQLite on this Python can
        # only open as a file -- is read into memory through a temp file deleted at once.
        sources.pop("lexical.sqlite", None)
        self._unlisted_mem: dict[str, list] = {}
        blob = sources.pop("unlisted.sqlite", None)
        if blob is not None:
            import os
            import sqlite3
            import tempfile
            handle, temp = tempfile.mkstemp(suffix=".sqlite")
            os.close(handle)
            try:
                Path(temp).write_bytes(blob)
                db = sqlite3.connect(temp)
                try:
                    for name, _url, reason, listed, meta in db.execute(
                            "SELECT name,url,reason,listed,meta FROM unlisted ORDER BY rowid"):
                        self._unlisted_mem.setdefault(name, []).append((json.loads(meta), reason, listed))
                finally:
                    db.close()
            finally:
                os.remove(temp)
        self._index_dir = None

        sources.clear()
        self._add_user_skills()
        self._user_vectors = self._encode_own(self._cli_meta[self._listed:])
        self._prepare_names()

    def _add_user_skills(self) -> None:
        """User-added skills take the rows after the index's own; they are in no index file."""
        from . import user_skills

        self._listed = len(self._cli_meta)
        self._cli_meta = self._cli_meta + user_skills.together(user_skills.load(self._user_dir),
                                                               getattr(self, "_own_skills", ()))

    def _encode_own(self, metas: list[dict]) -> list[tuple]:
        """(row vector, trigger vectors, description vector) for each of the user's own skills,
        the way build_index encodes a manifest: the row vector is the mean of the trigger
        vectors, or the description's. Vectors are kept on disk by the text they came from
        (own_vectors.py): a few hundred installed skills take a minute to encode otherwise."""
        from . import own_vectors
        from .build_index import PASSAGE_PREFIX, _encode_passages
        from .description_rank import passage

        texts = [[passage(meta), *(t for t in meta.get("triggers") or () if t.strip())] for meta in metas]

        def encode(batch):
            return _encode_passages(self._model, [PASSAGE_PREFIX + text for text in batch], self._model_name,
                                    normalize_embeddings=True, show_progress_bar=False).astype("float32")

        result = []
        # the compressed model's vectors differ a little from the full one's: kept in a file of their own
        for vectors in own_vectors.encode(texts, encode, self._model_name + getattr(self._model, "cache_tag", "")):
            result.append((vectors[1:].mean(axis=0) if len(vectors) > 1 else vectors[0], vectors[1:], vectors[0]))
        return result

    def closeness(self, row: int, texts) -> float:
        """How close in meaning a request is to one of the user's own skills: the highest cosine
        between any wording of the request and the skill's description or one of its phrases.
        A local index's own rows have no such number; they give -1."""
        self._load()
        if row < self._listed:
            return -1.0
        _, triggers, described = self._user_vectors[row - self._listed]
        best = -1.0
        for text in dict.fromkeys(t.strip() for t in texts if t and t.strip()):
            vector = self._query_vector(text)
            best = max(best, float(described @ vector), *(float(t @ vector) for t in triggers))
        return best

    def _query_vector(self, text: str):
        """One wording's vector, remembered for the few wordings of the request being answered."""
        kept = self.__dict__.setdefault("_query_vectors", {})
        if text not in kept:
            if len(kept) >= 16:
                kept.clear()
            kept[text] = self._encode(text)[0]
        return kept[text]

    def _row_vector(self, row: int) -> np.ndarray:
        listed = getattr(self, "_listed", len(self._cli_meta))
        return self._user_vectors[row - listed][0] if row >= listed else self._cli_index.reconstruct(row)

    def _prepare_names(self) -> None:
        self._name_ids = {}
        for idx, item in enumerate(self._cli_meta):
            key = item["name"].casefold()
            known = self._name_ids.get(key)
            if known is not None and item.get("project") and not self._cli_meta[known].get("project"):
                continue                  # a project's copy does not take the name from the user's own skill
            # Ambiguous names must still compete on semantic evidence.
            self._name_ids[key] = idx if key not in self._name_ids else None
        self._trigger_by_row: dict[int, list[int]] = {}
        self._example_by_row: dict[int, list[tuple[int, dict]]] = {}
        for i, meta in enumerate(self._trigger_meta):
            row = self._evidence_row(meta)
            if row is not None:
                self._trigger_by_row.setdefault(row, []).append(i)
        for i, meta in enumerate(self._example_meta):
            row = self._evidence_row(meta)
            if row is not None:
                self._example_by_row.setdefault(row, []).append((i, meta))

    def _evidence_row(self, metadata: dict) -> int | None:
        # Old indices have names only. A duplicate name cannot identify its owner.
        if "cli_row" not in metadata:
            return self._name_ids.get(metadata["cli_name"].casefold())
        row = metadata["cli_row"]
        if type(row) is int and 0 <= row < len(self._cli_meta):
            if self._cli_meta[row]["name"] == metadata["cli_name"]:
                return row
        return None

    def _candidates(self, query: str, q_vec: np.ndarray, depth: int | None = None, also=()):
        if self._reranker is not None and depth is None:
            scores, ids = self._cli_index.search(q_vec, self._cli_top_k)
            return [(int(i), float(s)) for i, s in zip(ids[0], scores[0]) if i >= 0], {}, set()
        depth = depth or max(24, self._cli_top_k)
        scores, ids = self._cli_index.search(q_vec, depth)
        means = {int(i): float(s) for i, s in zip(ids[0], scores[0]) if i >= 0}
        evidence = {}
        for index, metadata in ((self._trigger_index, self._trigger_meta),
                                (self._example_index, self._example_meta)):
            if index is None or not metadata:
                continue
            sims, hits = index.search(q_vec, depth)
            for pos, sim in zip(hits[0], sims[0]):
                if pos >= 0:
                    idx = self._evidence_row(metadata[pos])
                    if idx is not None:
                        evidence[idx] = max(float(sim), evidence.get(idx, -1.0))
        for n, (row_vec, trigger_vecs, _) in enumerate(getattr(self, "_user_vectors", ())):
            means[self._listed + n] = float(row_vec @ q_vec[0])
            if len(trigger_vecs):
                evidence[self._listed + n] = float((trigger_vecs @ q_vec[0]).max())

        named, mentions = self._named(query)
        # `also` holds the nearest descriptions: among row vectors, the means of written phrases
        # crowd skills without phrases out of the nearest rows before they are ever scored.
        for idx in (set(evidence) | mentions | set(also)
                    | {idx for w, idx in named.items() if "-" in w}) - means.keys():
            means[idx] = float(self._row_vector(idx) @ q_vec[0])
        return list(means.items()), evidence, mentions

    def _named(self, query: str) -> tuple[dict[str, int], set[int]]:
        """The skills whose names are in the request, and those of them it asks for by name."""
        # A name counts as asked for when it is the whole request or follows a word like "use".
        # A hyphenated word alone does not: follow-up, open-source and code-review are skill
        # names too, and pinning those put an unrelated skill first. It still becomes a candidate.
        words = re.findall(r"[a-z0-9][a-z0-9._-]*", query.casefold())
        named = {w: self._name_ids[w] for w in words if self._name_ids.get(w) is not None}
        return named, {idx for w, idx in named.items() if (
                           query.strip().casefold() == w or
                           re.search(r"(?:使用|用|呼叫|啟用|執行|指定|\buse\s+|\brun\s+|\bskill\s+)\s*[`「\x22']?"
                                     + re.escape(w) + r"(?![a-z0-9._-])", query, re.I))}

    def _own_order(self, texts: list[str], meaning: bool = True) -> tuple[list[int], dict[int, int]]:
        """Every skill on this machine, best first, when there is no index: closeness in meaning
        and shared words, added up. Either signal is scaled by its spread over these skills, and
        words count half. Closeness alone put skills described in the language of the request
        above the right one, and gave less than words alone. With 200 skills installed, skills not
        used for tuning, and the compressed model, the right one came first 95.8% of the time for a
        task named in Chinese and English (80.5% by closeness alone), 83.6% (50.3%) in Chinese
        alone, and 67.8% (28.6%) for an agent's rewrite of a described problem. meaning=False
        orders by words only, and leaves out the skills that share none."""
        from .lexical import KeywordIndex
        from .user_skills import own_first

        if getattr(self, "_own_words", None) is None:
            self._own_words = KeywordIndex(self._cli_meta)
        count = len(self._cli_meta)
        if not meaning:
            ranked = own_first(self._own_words.rank(texts, count), self._cli_meta)
            return ranked, dict.fromkeys(ranked[:_SUPPORT_RANK], 1)
        asked = np.stack([self._query_vector(text) for text in texts])
        near = np.stack([(np.vstack([described[None], triggers]) @ asked.T).max(axis=0)
                         for _, triggers, described in self._user_vectors])      # skills x wordings
        words = np.zeros(count)
        for row, score in self._own_words.scores(texts, count).items():
            words[row] = score

        def scaled(values):
            return (values - values.mean(axis=0)) / np.maximum(values.std(axis=0), 1e-9)
        close = scaled(near).mean(axis=1)
        total = close + _OWN_WORDS * scaled(words)
        pins = [mentions for mentions in (self._named(text)[1] for text in texts) if len(mentions) == 1]
        for row in set().union(*pins):
            total[row] += 1000
        support = {}
        for signal in (close, words):
            for row in np.argsort(-signal, kind="stable")[:_SUPPORT_RANK]:
                if signal[row] > 0:
                    support[int(row)] = support.get(int(row), 0) + 1
        return own_first((int(row) for row in np.argsort(-total, kind="stable")), self._cli_meta), support

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _encode(self, text: str) -> np.ndarray:
        return self._encode_all([text])

    def _encode_all(self, texts: list[str]) -> np.ndarray:
        """One row per text. Several texts go through the model as one batch, which costs
        little more than the longest of them alone. Safe to call from several threads."""
        assert self._model is not None
        texts = [text.encode("utf8", "replace").decode("utf8") for text in texts]   # half an emoji stops the tokenizer
        named = self._model_name in _MODEL_QUERY_PREFIXES   # Qwen3-Embedding: prompt_name, not a text prefix
        with _ENCODING:   # the model's tokenizer cannot be used by two threads at once
            return self._model.encode(texts if named else [_QUERY_PREFIX + text for text in texts],
                                      **({"prompt_name": "query"} if named else {}),
                                      normalize_embeddings=True, show_progress_bar=False).astype("float32")

    def _maxsim(self, cli_row: int, q_vec: np.ndarray) -> float:
        """Max cosine similarity between query and all triggers of a CLI."""
        if self._trigger_index is None:
            return 0.0
        indices = self._trigger_by_row.get(cli_row, [])
        if not indices:
            return 0.0
        if hasattr(self._trigger_index, "reconstruct_batch"):   # one call for the row's phrases, not one each
            t_vecs = self._trigger_index.reconstruct_batch(np.asarray(indices, dtype="int64"))
        else:
            t_vecs = np.zeros((len(indices), self._trigger_index.d), dtype="float32")
            for row, gidx in enumerate(indices):
                self._trigger_index.reconstruct(gidx, t_vecs[row])
        return float((t_vecs @ q_vec.T).flatten().max())

    def _candidate_summary(self, row: int, **fields: Any) -> dict[str, Any]:
        meta = self._cli_meta[row]
        result = {"name": meta["name"], **fields}
        if "source" in meta:
            result["source"] = _source(meta)
        if fields and meta.get("copies"):   # other repositories carry the same skill: see variants()
            result["copies"] = meta["copies"]
        if fields and meta.get("user"):
            result["user"] = True
        if fields and meta.get("installed"):
            result["installed"] = meta["installed"]
        if fields and meta.get("project"):
            result["project"] = True
        if fields and meta.get("safety"):
            result["safety"] = self._safety_note(meta)
        return result

    @staticmethod
    def _safety_note(meta: dict) -> dict[str, Any]:
        """The tier, and for a risky skill the reason a user should hear before using it."""
        safety = meta["safety"]
        note = {"tier": safety.get("tier", "unreviewed")}
        if note["tier"] in _WITH_REASON and safety.get("why"):
            note["why"] = safety["why"]
        if safety.get("audits"):   # skills.sh partners' verdicts, see benchmark/apply_audits.py
            note["audits"] = {a["provider"]: a["status"] + (f" ({a['risk']})" if a.get("risk") else "")
                              for a in safety["audits"]}
            if any(a["status"] == "fail" for a in safety["audits"]):
                note["audit_failed"] = True
        return note

    def _shown(self, row: int, include_danger: bool) -> bool:
        tier = _tier(self._cli_meta[row])
        return tier not in _NEVER_SHOWN and (include_danger or tier not in _ON_REQUEST)

    def _withheld(self) -> int:
        """How many listed skills a search may leave out for safety; 0 for an unreviewed index."""
        if getattr(self, "_withheld_count", None) is None:
            self._load_metadata()
            self._withheld_count = sum(_tier(m) in _NEVER_SHOWN | _ON_REQUEST for m in self._cli_meta)
        return self._withheld_count

    # ── Public API ────────────────────────────────────────────────────────────

    def search(self, query: str, *, k: int = 3, method: str = "hybrid",
               expanded_query: str | None = None, alt: str | None = None,
               details: bool = False, more: int = 0, include_danger: bool = False,
               also: tuple[str, ...] | list[str] = ()) -> list[dict]:
        """Return ranked skills without dispatching.

        alt is the same request in the other language (Chinese <-> English). Catalog text is
        matched far better within one language than across two, so both phrasings search every
        channel. also holds further wordings of the same request, searched the same way: when
        query is the caller's rewrite of a problem into the kind of skill that solves it, the
        person's own message belongs here, since some skills are described by the situation they
        help with and only that wording finds them. expanded_query is a keyword-only rewrite.
        With details, each result also
        carries its row id, description and support (see _SUPPORT_RANK), and the `more` results
        after the first k follow as an id, a name and one line: the reader of the list tells a
        fitting skill from a related one better than the ranking does, and a line costs little.
        Skills reviewed as malicious are left out, and dangerous ones unless include_danger.
        """
        if not 0 <= more <= 50:
            raise ValueError("more must be between 0 and 50")
        want = k + more if details else k
        withheld = self._withheld() if query.strip() else 0
        ranked, support = self._search_rows(query, min(200, want + min(withheld, 20)), method,
                                            expanded_query, alt, also=also)
        if withheld:
            ranked = [idx for idx in ranked if self._shown(idx, include_danger)]
        if ranked and max(ranked) >= getattr(self, "_listed", len(self._cli_meta)):
            from .user_skills import own_first
            ranked = own_first(ranked, self._cli_meta)
        if not details:
            return [self._candidate_summary(idx) for idx in ranked[:k]]
        brief = []
        for idx in ranked[k:want]:
            meta = self._cli_meta[idx]
            entry = {"id": idx, "name": meta["name"], "brief": _shorten(meta.get("description") or "", _BRIEF_CHARS)}
            if _tier(meta) in _WITH_REASON:
                entry["safety"] = _tier(meta)
            brief.append({**entry, **{key: True for key in ("user", "project") if meta.get(key)}})
        return [{"id": idx, **self._candidate_summary(
                    idx, description=_shorten(self._cli_meta[idx].get("description") or ""),
                    support=support.get(idx, 0))}
                for idx in ranked[:k]] + brief

    def describe(self, row: int, include_danger: bool = True) -> dict[str, Any]:
        """Everything a caller needs to use one search result: where an agent skill comes
        from, or the input schema and one example call of a CLI tool. A malicious skill, and
        with include_danger=False a dangerous one, gives its name and verdict only."""
        self._load_metadata()
        if type(row) is not int or not 0 <= row < len(self._cli_meta):
            raise ValueError(f"No skill with id {row!r}; use an id returned by search")
        meta = self._cli_meta[row]
        own = {key: meta[key] for key in ("user", "installed", "project") if meta.get(key)}
        if not self._shown(row, include_danger):   # name and verdict only: nothing that helps install it
            return {"id": row, "name": meta["name"], "safety": meta["safety"], **own}
        result = {"id": row, **{key: meta[key] for key in ("name", "description", "category", "source", "safety")
                                if meta.get(key)}, **own}
        if "source" in result:
            result["source"] = _source(meta, latest=True)
        if meta.get("params_schema"):
            result["input_schema"] = meta["params_schema"]
        if getattr(self, "_example_by_row", None) is None:
            self._prepare_names()
        examples = self._example_by_row.get(row)
        if examples:
            result["example"] = {key: examples[0][1][key] for key in ("query", "params")
                                 if key in examples[0][1]}
        return result

    def row_of(self, repo: str, name: str) -> int | None:
        """The id of the skill of this name from this GitHub repository, when the index lists it."""
        self._load_metadata()
        if getattr(self, "_row_by_source", None) is None:
            self._row_by_source = {}
            for row, meta in enumerate(self._cli_meta):
                key = (str((meta.get("source") or {}).get("repo") or "").casefold(), meta["name"].casefold())
                if key[0]:
                    self._row_by_source.setdefault(key, row)
        return self._row_by_source.get((repo.casefold(), name.casefold()))

    def names(self) -> set[str]:
        """The casefolded name of every listed skill. The hosted service keeps a name from a usage
        report only when it is one of these."""
        self._load_metadata()
        return {m["name"].casefold() for m in self._cli_meta[:getattr(self, "_listed", None)]}

    def variants(self, name: str, include_danger: bool = True) -> list[dict[str, Any]]:
        """Every skill with this name, most-starred first: the listed ones (with an id), and the
        ones the index left out as a copy of a listed skill or as too thin to match (no id; add
        one with `shaula-add <source.raw_url>`)."""
        from . import unlisted

        self._load_metadata()
        key = name.strip().casefold()
        found = [{"id": row, **self._candidate_summary(row, description=_shorten(m.get("description") or ""),
                                                        listed=True)}
                 for row, m in enumerate(self._cli_meta)
                 if m["name"].casefold() == key and self._shown(row, include_danger)]
        rows = (self._unlisted_mem.get(key, []) if self._pack is not None
                else unlisted.find(self._index_dir, name=key))
        for meta, reason, original in rows:
            entry = {"name": meta["name"], "description": _shorten(meta.get("description") or ""),
                     "listed": False, "reason": reason}
            if original is not None:
                entry["copy_of"] = original
            if "source" in meta:
                entry["source"] = _source(meta)
            found.append(entry)
        return sorted(found, key=lambda e: -((e.get("source") or {}).get("stars") or 0))

    def _own_skills_only(self, marker: str = "cli_index.faiss") -> bool:
        """True when there is no index but the user has added skills of their own (shaula-add):
        search then covers those alone. Neither one is an error that says how to get either."""
        if (self._index_dir / marker).exists():
            return False
        from . import user_skills

        if user_skills.load(self._user_dir) or getattr(self, "_own_skills", ()):
            return True
        raise RuntimeError(
            f"Index not found at {self._index_dir}, and no skills of your own. Add your own skills with "
            "`shaula-add PATH/TO/SKILL.md`, install a published index with `shaula-get-index`, "
            "or build one from manifests with `shaula-build-index`.")

    def _load_metadata(self) -> None:
        """Names and descriptions only: enough for keyword search and describe()."""
        if self._cli_meta:
            return
        if self._pack is not None:   # a sealed pack has no files to read names from; open it whole
            self._load()
            return
        path = self._index_dir / "cli_meta.json"
        if self._own_skills_only("cli_meta.json"):
            self._cli_meta = []
            self._add_user_skills()
            return
        with path.open(encoding="utf8") as stream:
            self._cli_meta = json.load(stream)
        examples = self._index_dir / "example_meta.json"
        if examples.exists():
            with examples.open(encoding="utf8") as stream:
                self._example_meta = json.load(stream)
        self._add_user_skills()

    def _lexical(self):
        if getattr(self, "_lexical_index", None) is None:
            from .lexical import FILE_NAME, LexicalIndex

            saved = self._index_dir / FILE_NAME if self._index_dir else None
            self._lexical_index = (LexicalIndex(path=saved) if saved and saved.exists()
                                   else LexicalIndex(self._cli_meta))
        return self._lexical_index

    def _description_vectors(self):
        """Row-aligned description vectors, or None when the sidecar was not prepared.

        They are read into memory as float32 once (about 3 KB a row, 520 MB for 170,000 skills):
        every hybrid search scans all of them."""
        if getattr(self, "_descriptions", None) is None:
            from .description_rank import open_vectors

            try:
                self._descriptions = np.asarray(open_vectors(
                    self._index_dir, self._cli_meta[:getattr(self, "_listed", None)], self._model_name),
                    dtype="float32")
            except (FileNotFoundError, ValueError, TypeError):
                self._descriptions = False
        return None if self._descriptions is False else self._descriptions

    def _search_rows(self, query, k, method, expanded_query, alt=None, *, description_candidates=None,
                     also=()):
        from .lexical import fuse_channels

        if method not in {"dense", "lexical", "hybrid", "reranked", "evidence"} or not 1 <= k <= 200:
            raise ValueError("Expected dense, lexical, hybrid, reranked or evidence search, and 1 <= k <= 200")
        if not query.strip():
            return [], {}
        if method == "lexical":
            self._load_metadata()
        else:
            self._load()
        depth = max(50, k)
        if description_candidates is None:
            description_candidates = method in {"hybrid", "reranked", "evidence"}
        description_candidates = description_candidates and method not in {"dense", "lexical"}
        texts = [query]
        for text in (alt, *also):
            if text and text.strip() and text.strip() not in {seen.strip() for seen in texts}:
                texts.append(text)
        if method in {"hybrid", "lexical"} and not getattr(self, "_listed", 1) and self._cli_meta and not expanded_query:
            ranked, support = self._own_order([text.strip() for text in texts], meaning=method == "hybrid")
            return ranked[:depth], support
        dense, lex, described, pins = [], [], [], set()
        handicap = _NO_PHRASE_HANDICAP if method == "hybrid" else 0.0
        # The phrasings are searched together: the keyword query, the scan of the descriptions
        # and the index lookups all run outside the interpreter lock, so four phrasings take
        # about as long as one. Each phrasing's results are then used in the order given.
        together = _threads()
        if method != "dense":
            keyword_jobs = [together.submit(self._lexical().search, text, depth) for text in texts]
        if method != "lexical":
            text_vecs = self._encode_all(texts)
            vectors = self._description_vectors() if description_candidates else None

            def nearest_and_candidates(n):
                near = _nearest(vectors, text_vecs[n], depth) if vectors is not None else []
                return near, self._candidates(texts[n], text_vecs[n:n + 1], depth, near)
            found = list(together.map(nearest_and_candidates, range(len(texts))))
        for n, text in enumerate(texts):
            if method != "lexical":
                text_vec = text_vecs[n:n + 1]
                near, (candidates, text_evidence, mentions) = found[n]
                signals = {idx:self._semantic_score(idx, mean, text_vec, text_evidence, mentions, handicap)
                           for idx,mean in candidates}
                text_scores = [(idx,score) for idx,(_,score) in signals.items()]
                dense.append([idx for idx, _ in sorted(text_scores, key=lambda item: -item[1])[:depth]])
                if len(mentions) == 1:
                    pins |= mentions
                if n == 0:
                    vec, evidence, scores = text_vec, text_evidence, text_scores
                    first_signals = signals
                # Chinese votes too: against mostly English descriptions it is weak, but it is
                # the only meaning match a skill without phrases gets from a Chinese request.
                if vectors is not None:
                    described.append(near)
            if method != "dense":
                lex.append(keyword_jobs[n].result())
        # The keyword and description indexes are files that hold no user-added skill. They would
        # outvote one on every search, so it takes the rank its meaning earned in those too.
        listed = getattr(self, "_listed", len(self._cli_meta))
        earned = {}
        for by_meaning in dense if getattr(self, "_user_vectors", None) else ():
            for rank, idx in enumerate(by_meaning):
                if idx >= listed:
                    earned[idx] = min(rank, earned.get(idx, rank))
        for view in [*lex, *described]:
            for idx, rank in sorted(earned.items(), key=lambda item: item[1]):
                if idx not in view:
                    view.insert(min(rank, len(view)), idx)
        expanded = []
        if method != "dense" and expanded_query and expanded_query.strip() != query.strip():
            expanded = self._lexical().search(expanded_query, depth)
        # Phrasings and the rewrite are views of one channel, not extra votes.
        channels = [dense, [*lex, expanded], described]
        # Keywords cannot cross languages: a Chinese wording never shares a term with a skill
        # that has no written phrases and an English description, so in the keyword channel that
        # miss is not held against it (see fuse_channels). The meaning channels do cross languages,
        # if weakly, and there a miss stays a miss: the same allowance there cost skills with
        # phrases more than it gave the rest. Measured on 3,579 searches: drawn at random from the
        # whole index, direct requests 66.0% -> 75.3% top 8; popular skills with phrases 74.3% -> 72.7%.
        spoken = ["zh" if _HAN.search(text) else "en" for text in texts]
        languages = [None, [*(spoken if lex else []), "zh" if _HAN.search(expanded_query or "") else "en"], None]
        own = {}

        def only_language(idx):
            if idx not in own:
                own[idx] = self._only_language(idx)
            return own[idx]
        ranked = fuse_channels(channels, (1.0, 1.0, _DESCRIPTION_VOTE), pins, languages=languages,
                               own_language=only_language if method != "lexical" else None)
        support = {}
        for views in channels:
            for idx in {idx for view in views for idx in view[:_SUPPORT_RANK]}:
                support[idx] = support.get(idx, 0) + 1
        if method in {"reranked","evidence"} and ranked:
            from .description_rank import evidence_order, open_vectors, reorder

            listed = getattr(self, "_listed", len(self._cli_meta))
            if self._description_vectors() is None:   # raise the reason instead of skipping
                self._descriptions = np.asarray(
                    open_vectors(self._index_dir, self._cli_meta[:listed], self._model_name), dtype="float32")
            semantic = ({idx:max(pair) for idx,pair in first_signals.items()}
                        if method == "evidence" else dict(scores))
            for idx in ranked:
                if idx not in semantic:
                    mean = float(self._row_vector(idx) @ vec[0])
                    signal = self._semantic_score(idx, mean, vec, evidence, pins)
                    semantic[idx] = max(signal) if method == "evidence" else signal[1]
            desc = np.stack([self._descriptions[idx].astype("float32") if idx < listed
                             else self._user_vectors[idx - listed][2] for idx in ranked])
            similarities = np.einsum("ij,j->i", desc, vec[0])
            if method == "evidence":
                ranked = evidence_order(ranked, semantic, similarities, query, self._cli_meta, pins)
            else:
                ranked = reorder(ranked, semantic, similarities, lex[0], expanded, pins)
        return ranked, support

    def _only_language(self, idx):
        """The one language a catalog skill can be matched in: that of its name and description,
        when nobody wrote phrases for it (written phrases come in Chinese and English). None for a
        skill with phrases and for the user's own skills."""
        if idx >= getattr(self, "_listed", len(self._cli_meta)) or self._trigger_by_row.get(idx):
            return None
        meta = self._cli_meta[idx]
        return "zh" if _HAN.search(f"{meta.get('name') or ''} {meta.get('description') or ''}") else "en"

    def _semantic_score(self, idx, mean, vec, evidence, mentions, handicap=0.0):
        # A skill nobody wrote phrases for has no best phrase. Scoring that as 0 put every such
        # skill below any annotated one of equal fit, so it competes on its own similarity.
        best_trigger = self._maxsim(idx, vec)
        phrased = bool(self._trigger_by_row.get(idx))
        phrase = best_trigger if phrased else mean
        score = max(self._rerank_alpha * mean + (1-self._rerank_alpha) * phrase,
                    .35 * mean + .65 * evidence.get(idx, -1.0))
        if not phrased and idx not in evidence:   # no phrase and no example to be matched on
            score += handicap
        return best_trigger, 1.0 if mentions == {idx} else score

    def route(self, query: str) -> dict[str, Any]:
        """
        Route a natural language query to the appropriate CLI tool.

        Returns one of two response shapes:

        Route response::

            {
                "action": "route",
                "cli": "csv-stat",
                "cli_meta": {...},
                "params": {"file": "data.csv"},
                "missing_params": [],  # Path A only: params the caller still has to fill
                "example": {...},      # Path A only: the example that was reused
                "confidence": 0.94,
                "ex_score": 0.91,
                "source": "A",        # "A" = template, "B" = LLM
                "top3": [{"name": ..., "score": ...}, ...],
                "latency_ms": 36.2
            }

        Clarify response (low confidence)::

            {
                "action": "clarify",
                "choices": [{"name": ..., "description": ...}, ...],
                "latency_ms": 34.1
            }
        """
        t0 = time.perf_counter()
        self._load()

        # Stage 1: FAISS mean-sim retrieval
        q_vec = self._encode(query)
        candidates, evidence, mentions = self._candidates(query, q_vec)
        # Routing picks a skill for the caller, so it never picks one a search would withhold.
        candidates = [(idx, mean) for idx, mean in candidates if self._shown(idx, False)]
        mentions = {idx for idx in mentions if self._shown(idx, False)}
        if not candidates:
            return {"action": "clarify", "choices": [],
                    "latency_ms": round((time.perf_counter() - t0) * 1000, 1)}

        if self._reranker is not None:
            # Cross-encoder reranking: replace MaxSim with Qwen3-Reranker scores
            idx_list = [idx for idx, _ in candidates]
            cand_metas = [self._cli_meta[idx] for idx in idx_list]
            ranked_pairs = self._reranker.rerank(query, cand_metas)
            meta_to_idx = {id(meta): idx for meta, idx in zip(cand_metas, idx_list)}
            reranked = [
                (meta_to_idx[id(meta)], 0.0, 0.0, score)
                for meta, score in ranked_pairs
            ]
            rerank_method = "cross-encoder"
        else:
            # Default MaxSim heuristic
            scored = []
            for idx, mean_sim in candidates:
                max_sim, combined = self._semantic_score(idx, mean_sim, q_vec, evidence, mentions)
                scored.append((idx, mean_sim, max_sim, combined))
            reranked = sorted(scored, key=lambda x: x[3], reverse=True)
            rerank_method = "maxsim"

        reranked = reranked[:self._cli_top_k]
        top3 = [
            self._candidate_summary(idx, score=round(combined, 4))
            for idx, _, _, combined in reranked
        ]

        best_idx = reranked[0][0]
        best_score = reranked[0][3]
        second_score = reranked[1][3] if len(reranked) > 1 else 0.0
        best_cli_meta = self._cli_meta[best_idx]
        cli_name = best_cli_meta["name"]

        # Clarify check — reranker outputs p(yes) probabilities, not cosine similarities,
        # so use a much lower threshold (0.3) when a cross-encoder is active.
        clarify_threshold = 0.30 if self._reranker is not None else self._clarify_min_score
        clarify_gap = 0.05 if self._reranker is not None else self._clarify_min_gap
        if best_score < clarify_threshold and (best_score - second_score) < clarify_gap:
            return {
                "action": "clarify",
                "choices": [
                    self._candidate_summary(idx, description=self._cli_meta[idx].get("description", ""))
                    for idx, *_ in reranked
                ],
                "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
            }

        # Stage 2: Example matching
        ex_entries = self._example_by_row.get(best_idx, [])
        best_ex_score = 0.0
        best_example: dict[str, Any] = {}

        if ex_entries:
            ex_indices = [i for i, _ in ex_entries]
            ex_vecs = np.zeros((len(ex_indices), self._example_index.d), dtype="float32")
            for row, gidx in enumerate(ex_indices):
                self._example_index.reconstruct(gidx, ex_vecs[row])
            sims = (ex_vecs @ q_vec.T).flatten()
            best_row = int(sims.argmax())
            best_ex_score = float(sims[best_row])
            best_example = ex_entries[best_row][1]

        # Path A / B split — Path B returns empty params (no API call here).
        # Caller can fill them with their own logic / LLM if desired.
        source = "A" if best_ex_score >= self._example_threshold else "B"
        reuse: dict[str, Any] = {"params": {}}
        if source == "A":
            params, missing = _reuse_params(best_example, query)
            reuse = {"params": params, "missing_params": missing,
                     "example": {key: best_example[key] for key in ("query", "params")
                                 if key in best_example}}

        return {
            "action": "route",
            "cli": cli_name,
            "cli_meta": best_cli_meta,
            **reuse,
            "confidence": round(best_score, 4),
            "ex_score": round(best_ex_score, 4),
            "source": source,
            "rerank_method": rerank_method,
            "top3": top3,
            "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
        }
