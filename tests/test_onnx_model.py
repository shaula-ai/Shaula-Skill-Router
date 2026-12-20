"""The compressed search model (onnx_model.py): which folder is used, and how vectors are made."""
import json
import os
import sys
from types import SimpleNamespace

import numpy as np
import pytest

from shaula.router import onnx_model

MODEL = "intfloat/multilingual-e5-base"


def made(folder, model=MODEL):
    folder.mkdir(exist_ok=True)
    (folder / onnx_model.INFO).write_text(json.dumps(
        {"model": model, "weights": "avx2", "width": 3, "pad_id": 1, "pad_token": "<pad>"}), encoding="utf8")
    return folder


class Tokens:
    """One token per character; id 1 pads."""

    def encode_batch(self, texts):
        longest = max(map(len, texts))
        return [SimpleNamespace(ids=[ord(c) for c in t] + [1] * (longest - len(t)),
                                attention_mask=[1] * len(t) + [0] * (longest - len(t))) for t in texts]


class Session:
    """A token's vector is (its id, 1, 0); a padding token's is large, so pooling it would show."""

    def __init__(self):
        self.batches = []

    def get_inputs(self):
        return [SimpleNamespace(name="input_ids"), SimpleNamespace(name="attention_mask")]

    def run(self, _, feed):
        ids = feed["input_ids"]
        self.batches.append(len(ids))
        out = np.zeros((*ids.shape, 3), dtype=np.float32)
        out[..., 0], out[..., 1] = np.where(ids == 1, 9999, ids), 1
        return [out]


def test_the_full_model_is_used_unless_a_folder_is_named(tmp_path, monkeypatch):
    monkeypatch.delenv(onnx_model.ENV, raising=False)
    assert onnx_model.folder(MODEL) is None
    monkeypatch.setenv(onnx_model.ENV, str(made(tmp_path / "ok")))
    assert onnx_model.folder(MODEL) == tmp_path / "ok"


def test_a_folder_that_does_not_match_the_index_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv(onnx_model.ENV, str(tmp_path / "missing"))
    with pytest.raises(ValueError, match="not a folder made by"):
        onnx_model.folder(MODEL)
    monkeypatch.setenv(onnx_model.ENV, str(made(tmp_path / "other", "another/model")))
    with pytest.raises(ValueError, match="this index needs"):
        onnx_model.folder(MODEL)


def test_a_vector_is_the_mean_of_the_tokens_without_padding(tmp_path):
    session = Session()
    model = onnx_model.OnnxModel(made(tmp_path / "m"), session, Tokens())
    assert model.get_sentence_embedding_dimension() == 3 and model.cache_tag == "#onnx-avx2"

    plain = model.encode(["ab", "abcd", "a"])                      # padded to four tokens, in the order given
    assert plain.dtype == np.float32
    assert np.allclose(plain, [[97.5, 1, 0], [98.5, 1, 0], [97, 1, 0]])

    unit = model.encode(["ab", "abcd"], normalize_embeddings=True, show_progress_bar=False)
    assert np.allclose(np.linalg.norm(unit, axis=1), 1)
    assert model.encode("ab").shape == (3,)

    session.batches.clear()
    many = model.encode(["a" * n for n in range(1, 8)], batch_size=3)
    assert session.batches == [3, 3, 1] and np.allclose(many[:, 0], 97) and len(many) == 7


def test_the_router_loads_the_compressed_model_when_it_is_named(tmp_path, monkeypatch):
    from shaula.router import router

    monkeypatch.setenv(onnx_model.ENV, str(made(tmp_path / "m")))
    monkeypatch.setattr(onnx_model, "OnnxModel", lambda path: ("compressed", path))
    monkeypatch.setitem(sys.modules, "sentence_transformers", None)   # importing it would fail: it is not needed
    assert router._load_model(MODEL) == ("compressed", tmp_path / "m")


@pytest.mark.skipif(not os.environ.get("SHAULA_TEST_ONNX_MODEL"), reason="set SHAULA_TEST_ONNX_MODEL to a made folder")
def test_the_real_compressed_model_puts_like_meanings_together():
    model = onnx_model.OnnxModel(os.environ["SHAULA_TEST_ONNX_MODEL"])
    a, b, c = model.encode(["query: merge two PDF files", "query: 把兩個 PDF 合併成一個", "query: bake sourdough bread"],
                           normalize_embeddings=True)
    assert a.shape == (model.get_sentence_embedding_dimension(),) and a @ b > a @ c
