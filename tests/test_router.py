"""
test_router.py — Unit tests for Shaula Skill Router router

These tests use a minimal mock index and do not require FAISS or real embeddings.
For integration tests with the full index, see tests/test_integration.py.
"""

from __future__ import annotations

import json
from unittest.mock import ANY, MagicMock, patch

import numpy as np
import pytest

from shaula.router.manifest import load_manifest, validate_manifest, ManifestError


# ── Manifest tests ─────────────────────────────────────────────────────────────

def test_validate_manifest_valid():
    manifest = {
        "name": "csv-stat",
        "description": "CSV statistics calculator",
        "intent_triggers": ["analyze csv", "csv stats", "csv statistics"],
        "input_schema": {"type": "object", "properties": {"file": {"type": "string"}}},
        "examples": [{"query": "analyze sales.csv", "params": {"file": "sales.csv"}}],
    }
    errors = validate_manifest(manifest)
    assert errors == []


def test_validate_manifest_missing_fields():
    errors = validate_manifest({"name": "csv-stat"})
    assert any("Missing required fields" in e for e in errors)


def test_validate_manifest_too_few_triggers():
    manifest = {
        "name": "csv-stat",
        "description": "desc",
        "intent_triggers": ["only one trigger"],
        "input_schema": {},
    }
    errors = validate_manifest(manifest)
    assert any("intent_triggers" in e for e in errors)


def test_validate_manifest_example_missing_query():
    manifest = {
        "name": "csv-stat",
        "description": "desc",
        "intent_triggers": ["a", "b", "c"],
        "input_schema": {},
        "examples": [{"params": {"file": "x.csv"}}],  # missing query
    }
    errors = validate_manifest(manifest)
    assert any("query" in e for e in errors)


def test_load_manifest_file_not_found():
    with pytest.raises(FileNotFoundError):
        load_manifest("/nonexistent/path/manifest.json")


# ── Router smoke tests (mocked) ────────────────────────────────────────────────

def _make_mock_router():
    """Build a SkillRouter instance with all FAISS/model state mocked out."""
    from shaula.router.router import SkillRouter

    router = SkillRouter.__new__(SkillRouter)
    router._index_dir = None
    router._model_name = "mock"
    router._cli_top_k = 3
    router._example_threshold = 0.85
    router._clarify_min_score = 0.82
    router._clarify_min_gap = 0.010
    router._rerank_alpha = 0.7
    router._llm_backend = None
    router._reranker = None

    # Minimal mock state
    router._model = MagicMock()
    router._model.encode.return_value = np.ones((1, 4), dtype="float32")

    router._cli_meta = [
        {"name": "csv-stat", "description": "CSV statistics"},
        {"name": "term-plot", "description": "Terminal plot"},
        {"name": "csv-sql", "description": "SQL on CSV"},
    ]
    router._trigger_meta = []
    router._example_meta = [
        {"cli_name": "csv-stat", "query": "analyze csv", "params": {"file": "data.csv"}},
    ]

    # Mock FAISS index
    mock_cli_index = MagicMock()
    mock_cli_index.search.return_value = (
        np.array([[0.95, 0.88, 0.75]], dtype="float32"),
        np.array([[0, 1, 2]]),
    )
    router._cli_index = mock_cli_index

    mock_example_index = MagicMock()
    mock_example_index.d = 4
    mock_example_index.reconstruct = lambda i, buf: buf.__setitem__(slice(None), np.ones(4, dtype="float32"))
    router._example_index = mock_example_index
    mock_example_index.search.return_value = (
        np.array([[0.1]], dtype="float32"), np.array([[0]])
    )

    router._trigger_index = None

    router._prepare_names()
    return router


def test_router_route_returns_action_route():
    router = _make_mock_router()
    result = router.route("analyze my csv file")
    assert result["action"] == "route"
    assert result["cli"] == "csv-stat"
    assert "confidence" in result
    assert "latency_ms" in result


def test_router_route_path_a():
    """High example similarity → Path A, no LLM call."""
    router = _make_mock_router()
    result = router.route("show me stats for data.csv")
    # Mock returns identical vectors → sim=1.0 → Path A
    assert result["source"] == "A"


def test_named_skill_outside_centroid_candidates():
    router = _make_mock_router()
    router._cli_index.search.return_value = (np.array([[0.95]]), np.array([[0]]))
    router._cli_index.reconstruct.return_value = np.zeros(4, dtype="float32")
    assert router.route("請使用 term-plot 畫圖")["cli"] == "term-plot"


def test_example_can_retrieve_missing_skill():
    router = _make_mock_router()
    router._cli_index.search.return_value = (np.array([[0.60]]), np.array([[2]]))
    router._cli_index.reconstruct.return_value = np.zeros(4, dtype="float32")
    router._example_index.search.return_value = (np.array([[0.96]]), np.array([[0]]))
    assert router.route("show file statistics")["cli"] == "csv-stat"


def test_hybrid_search_adds_description_only_candidate():
    router = _make_mock_router()
    router._cli_meta.append({"name": "converter", "description": "create timecodes from subtitles"})
    router._prepare_names()
    query = "create timecodes"
    assert "converter" not in [x["name"] for x in router.search(query,k=4,method="dense")]
    assert "converter" in [x["name"] for x in router.search(query,k=4)]
    assert router.search("???",method="lexical") == []
    assert router.search("逐字稿",method="lexical",expanded_query=query)[0]["name"] == "converter"
    assert router.search("   ") == []


def test_lexical_search_needs_only_metadata(tmp_path):
    from shaula.router.router import SkillRouter

    (tmp_path / "cli_meta.json").write_text(json.dumps([{"name": "paper", "description": "format citations"}]))
    router = SkillRouter(index_dir=tmp_path)
    assert router.search("citations", method="lexical") == [{"name": "paper"}]
    assert router._model is None


def test_description_can_promote_lexical_only_source():
    router = _make_mock_router()
    router._cli_meta.append({"name":"converter","description":"create timecodes"})
    router._prepare_names()
    router._cli_index.reconstruct.return_value = np.full(4,.15,dtype=np.float32)
    # Hybrid also takes a (smaller) description vote once vectors exist, so compare without them.
    before = router.search("create timecodes",k=4,method="hybrid")
    router._descriptions = np.zeros((4,4),dtype=np.float16)
    router._descriptions[3] = .25
    after = router.search("create timecodes",k=4,method="reranked")
    baseline_rows, _ = router._search_rows("create timecodes", 3, "hybrid", None, description_candidates=False)
    reranked_rows, _ = router._search_rows("create timecodes", 3, "reranked", None, description_candidates=False)
    assert set(baseline_rows) == set(reranked_rows)
    evidence_rows, _ = router._search_rows("create timecodes", 3, "evidence", None, description_candidates=False)
    assert set(evidence_rows) == set(baseline_rows)
    assert before[0] != after[0]
    assert after[0]["name"] == "converter"
    assert {r["name"] for r in before} == {r["name"] for r in after}


def test_discovery_reranking_keeps_description_only_candidates():
    router = _make_mock_router()
    router._cli_meta.append({"name": "converter", "description": "create timecodes"})
    router._prepare_names()
    router._cli_index.reconstruct.return_value = np.zeros(4, dtype=np.float32)
    router._descriptions = np.zeros((4, 4), dtype=np.float16)
    pure_dual, _ = router._search_rows("video editing", 4, "hybrid", None, description_candidates=False)
    assert 3 not in pure_dual
    baseline, _ = router._search_rows("video editing", 4, "hybrid", None)
    assert 3 in baseline
    for method in ("reranked", "evidence"):
        challenger, _ = router._search_rows("video editing", 4, method, None)
        assert set(challenger) == set(baseline)


def test_same_name_trigger_retrieves_its_own_source():
    router = _make_mock_router()
    source = {"repo": "different/tool", "path": "SKILL.md"}
    router._cli_meta[1] = {"name": "csv-stat", "source": source}
    router._cli_index.search.return_value = (np.array([[0.85]]), np.array([[0]]))
    router._cli_index.reconstruct.return_value = np.full(4, 0.21, dtype="float32")
    router._trigger_index = MagicMock()
    router._trigger_index.d = 4
    router._trigger_index.search.return_value = (np.array([[0.96]]), np.array([[0]]))
    router._trigger_index.reconstruct = lambda i, buf: buf.fill(0.24)
    router._trigger_meta = [{"cli_row": 1, "cli_name": "csv-stat"}]
    router._example_meta[0]["cli_row"] = 0
    router._prepare_names()

    result = router.route("show file statistics")

    assert result["cli_meta"]["source"] == source
    assert result["top3"][0]["source"] == source
    assert result["source"] == "B"
    assert result["params"] == {}


def test_old_index_does_not_share_ambiguous_examples():
    router = _make_mock_router()
    router._cli_meta[1] = {"name": "csv-stat"}
    router._prepare_names()

    result = router.route("show file statistics")

    assert result["cli"] == "csv-stat"
    assert result["source"] == "B"
    assert result["params"] == {}


def test_reranker_keeps_same_name_sources_separate():
    router = _make_mock_router()
    first, second = {"repo": "owner/one"}, {"repo": "owner/two"}
    router._cli_meta[0]["source"] = first
    router._cli_meta[1] = {"name": "csv-stat", "source": second}
    router._reranker = MagicMock()
    router._reranker.rerank.side_effect = lambda q, rows: [(rows[0], .95), (rows[1], .90)]
    router._prepare_names()

    result = router.route("show file statistics")

    assert [r["source"] for r in result["top3"]] == [first, second]


def test_build_indices_records_evidence_owner_for_duplicate_names():
    from shaula.router.build_index import build_indices

    source_a, source_b = {"repo": "owner/one"}, {"repo": "owner/two"}
    manifests = [
        {"name": "shared", "source": source, "intent_triggers": [text],
         "examples": [{"query": text, "params": {"label": text}}]}
        for source, text in ((source_a, "first"), (source_b, "second"))
    ]
    model = MagicMock()
    model.encode.return_value = np.eye(2, dtype="float32")

    _, cli, _, triggers, _, examples, _ = build_indices(manifests, model)

    assert [row["source"] for row in cli] == [source_a, source_b]
    assert [row["cli_row"] for row in triggers] == [0, 1]
    assert [row["cli_row"] for row in examples] == [0, 1]


def test_router_clarify_on_low_confidence():
    router = _make_mock_router()
    # Set scores too close and too low
    router._cli_index.search.return_value = (
        np.array([[0.80, 0.799, 0.75]], dtype="float32"),
        np.array([[0, 1, 2]]),
    )
    result = router.route("something ambiguous")
    assert result["action"] == "clarify"
    assert "choices" in result
    assert len(result["choices"]) > 0


def test_route_never_picks_a_withheld_skill():
    router = _make_mock_router()
    router._cli_meta[0]["safety"] = {"tier": "malicious", "why": "Steals keys."}
    router._cli_meta[1]["safety"] = {"tier": "danger", "why": "Loads remote steps."}
    result = router.route("analyze my csv file")
    assert result["cli"] == "csv-sql"
    assert [c["name"] for c in result["top3"]] == ["csv-sql"]
    assert router.route("use csv-stat on data.csv")["cli"] == "csv-sql"
    router._cli_meta[2]["safety"] = {"tier": "malicious"}
    assert router.route("analyze my csv file") == {"action": "clarify", "choices": [], "latency_ms": ANY}


def test_hyphenated_word_is_not_a_request_for_the_skill_of_that_name():
    router = _make_mock_router()
    router._cli_index.search.return_value = (np.array([[0.95]]), np.array([[0]]))
    router._cli_index.reconstruct.return_value = np.zeros(4, dtype="float32")
    assert router.route("draw a term-plot style chart from my csv")["cli"] == "csv-stat"
    assert router.route("term-plot")["cli"] == "term-plot"
    assert router.route("run term-plot on this")["cli"] == "term-plot"
