"""The search model in compressed form: a quarter of the size, no PyTorch.

benchmark/make_onnx_model.py turns the model an index was built with into an ONNX file with
8-bit weights. This module runs it with onnxruntime and tokenizers (the "onnx" extra), and
gives the router the two calls it makes on a sentence-transformers model. The router uses it
when SHAULA_ONNX_MODEL names the folder the script wrote; indexes are still built with the
full model, and one index serves both.

Measured on 2026-12-17 with multilingual-e5-base (x86, avx2 weights), same index, same
searches: the intended skill in the first 8 results 94.9% of 806 searches (94.5% with the full
model), first 67.6% (67.5%); the file is 265 MB (1,058 MB), a search's vector takes 8 ms
(33 ms). The weights made for Arm have not been measured on an Arm machine.
"""
import json
import os
from pathlib import Path

import numpy as np

ENV = "SHAULA_ONNX_MODEL"
INFO = "shaula_onnx.json"
MAX_TOKENS = 512


def folder(model_name):
    """The folder of the compressed form of this model, or None: the router then loads the
    full model. A folder made from another model is refused, since its vectors would not
    match the index."""
    named = os.environ.get(ENV, "").strip()
    if not named:
        return None
    path = Path(named).expanduser()
    try:
        info = json.loads((path / INFO).read_text(encoding="utf8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{ENV} is {named}, which is not a folder made by make_onnx_model.py ({exc})") from None
    if info.get("model") != model_name:
        raise ValueError(f"{ENV} holds {info.get('model')}, and this index needs {model_name}")
    return path


class OnnxModel:
    """encode() and get_sentence_embedding_dimension() as the router calls them. The vector of
    a text is the mean of its token vectors, which is how the e5 models pool."""

    def __init__(self, path, session=None, tokenizer=None):
        path = Path(path)
        info = json.loads((path / INFO).read_text(encoding="utf8"))
        self.cache_tag = "#onnx-" + info["weights"]   # own_vectors keeps these apart from the full model's
        if session is None:
            import onnxruntime
            if hasattr(onnxruntime, "disable_telemetry_events"):   # newer builds report usage unless told not to
                onnxruntime.disable_telemetry_events()
            session = onnxruntime.InferenceSession(str(path / "model.onnx"), providers=["CPUExecutionProvider"])
        if tokenizer is None:
            from tokenizers import Tokenizer
            tokenizer = Tokenizer.from_file(str(path / "tokenizer.json"))
            tokenizer.enable_truncation(MAX_TOKENS)
            tokenizer.enable_padding(pad_id=info["pad_id"], pad_token=info["pad_token"])
        self._session, self._tokenizer = session, tokenizer
        self._inputs = {entry.name for entry in session.get_inputs()}
        self._width = info["width"]

    def get_sentence_embedding_dimension(self):
        return self._width

    def encode(self, sentences, normalize_embeddings=False, batch_size=32, **_):
        if isinstance(sentences, str):
            return self.encode([sentences], normalize_embeddings, batch_size)[0]
        result = np.zeros((len(sentences), self._width), dtype=np.float32)
        longest_first = sorted(range(len(sentences)), key=lambda i: -len(sentences[i]))   # little padding per batch
        for start in range(0, len(longest_first), batch_size):
            rows = longest_first[start:start + batch_size]
            encoded = self._tokenizer.encode_batch([sentences[i] for i in rows])
            ids = np.array([e.ids for e in encoded], dtype=np.int64)
            mask = np.array([e.attention_mask for e in encoded], dtype=np.int64)
            feed = {"input_ids": ids, "attention_mask": mask}
            if "token_type_ids" in self._inputs:
                feed["token_type_ids"] = np.zeros_like(ids)
            tokens = self._session.run(None, feed)[0]
            weight = mask[..., None].astype(np.float32)
            vectors = (tokens * weight).sum(axis=1) / weight.sum(axis=1)
            if normalize_embeddings:
                vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
            result[rows] = vectors
        return result
