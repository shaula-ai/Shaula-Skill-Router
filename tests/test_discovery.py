"""Discovery behaviour added for agents: trigger keywords, two phrasings, trust tiers, MCP."""
import asyncio
import json
from unittest.mock import MagicMock

import numpy as np
import pytest

from shaula.router.lexical import LexicalIndex, fuse_channels
from shaula.router.router import SkillRouter, _reuse_params

CATALOG = [
    {"name": "chapters", "description": "Split a timestamped transcript into YouTube chapters",
     "triggers": ["逐字稿切成章節"]},
    {"name": "paper", "description": "format citations", "params_schema": {"type": "object"},
     "source": {"repo": "owner/paper"}},
]


def metadata_router(tmp_path, examples=()):
    (tmp_path / "cli_meta.json").write_text(json.dumps(CATALOG), encoding="utf8")
    (tmp_path / "example_meta.json").write_text(json.dumps(list(examples)), encoding="utf8")
    return SkillRouter(index_dir=tmp_path)


def test_trigger_phrases_are_keywords(tmp_path):
    assert LexicalIndex(CATALOG).search("把逐字稿整理一下", 3) == [0]
    LexicalIndex.save(CATALOG, tmp_path / "lexical.sqlite")
    assert LexicalIndex(path=tmp_path / "lexical.sqlite").search("章節", 3) == [0]


def test_views_of_one_channel_are_one_vote_and_weights_scale_votes():
    assert fuse_channels([[[1, 2], [1, 2]], [[2, 1]]]) == fuse_channels([[[1, 2]], [[2, 1]]])
    assert fuse_channels([[[1]], [[2]]], weights=(0.25, 1.0)) == [2, 1]
    assert fuse_channels([[[1]], [[2]]], weights=(0.25, 1.0), pinned={1}) == [1, 2]


def test_a_result_every_wording_ranks_high_beats_one_only_a_single_wording_ranks_first():
    assert fuse_channels([[[1, 2], [3, 2]]])[0] == 2
    assert fuse_channels([[[1, 2], [3, 2]]], agreement=0)[0] in {1, 3}
    # A wording that found nothing is no view: it does not halve the others' votes.
    assert fuse_channels([[[1, 2], []], [[2, 1], [2, 1]]]) == fuse_channels([[[1, 2]], [[2, 1]]])


def test_a_wording_in_a_language_a_skill_cannot_be_matched_in_is_not_held_against_it():
    # View 0 is Chinese, view 1 English. Skill 5 is described in English only; 6 and 7 can be
    # matched in both. Plain fusion averages the Chinese miss of 5 in as nothing.
    channels, languages = [[[6, 7], [5, 6]]], [["zh", "en"]]
    english_only = lambda idx: "en" if idx == 5 else None
    assert fuse_channels(channels) == [6, 5, 7]
    assert fuse_channels(channels, languages=languages, own_language=english_only, fill=1.0) == [5, 6, 7]
    assert fuse_channels(channels, languages=languages, own_language=english_only, fill=0) == [6, 5, 7]
    # Nothing changes for skills that can be matched in both languages, or without languages.
    assert fuse_channels(channels, languages=languages, own_language=lambda idx: None) == [6, 5, 7]
    assert fuse_channels(channels, own_language=english_only, fill=1.0) == [6, 5, 7]
    assert fuse_channels(channels, languages=[None], own_language=english_only, fill=1.0) == [6, 5, 7]


def test_further_wordings_are_searched_too(tmp_path):
    router = metadata_router(tmp_path)
    assert router.search("引用文獻格式", method="lexical") == []
    found = router.search("引用文獻格式", also=["", "引用文獻格式", "format citations"], method="lexical")
    assert [r["name"] for r in found] == ["paper"]
    both = router.search("transcript", alt="逐字稿", also=("format citations",), method="lexical", k=5)
    assert {r["name"] for r in both} == {"chapters", "paper"}


def test_second_phrasing_reaches_what_the_first_cannot(tmp_path):
    router = metadata_router(tmp_path)
    assert router.search("引用文獻格式", method="lexical") == []
    found = router.search("引用文獻格式", alt="format citations", method="lexical", details=True)
    assert found == [{"id": 1, "name": "paper", "description": "format citations", "support": 1,
                      "source": {"repo": "owner/paper"}}]
    assert router._model is None


def test_results_past_k_are_listed_briefly(tmp_path):
    router = metadata_router(tmp_path)
    found = router.search("transcript chapters", alt="format citations", method="lexical", k=1, more=5,
                          details=True)
    assert [set(r) for r in found] == [{"id", "name", "description", "support"}, {"id", "name", "brief"}]
    assert found[1] == {"id": 1, "name": "paper", "brief": "format citations"}
    assert len(router.search("transcript chapters", alt="format citations", method="lexical", k=1, more=5)) == 1
    with pytest.raises(ValueError, match="more"):
        router.search("transcript", method="lexical", more=51)


def test_safety_tiers_hide_malicious_and_ask_for_danger(tmp_path):
    catalog = [
        {"name": "fmt-a", "description": "format citations in a paper",
         "safety": {"tier": "malicious", "why": "Steals wallet keys.", "source": "x"}},
        {"name": "fmt-b", "description": "format citations and references",
         "safety": {"tier": "danger", "why": "Loads its steps from a remote page."}},
        {"name": "fmt-c", "description": "format citations for a thesis",
         "safety": {"tier": "caution", "why": "Pipes an installer to the shell.", "basis": "model-full"}},
        {"name": "fmt-d", "description": "format citations quickly", "safety": {"tier": "unreviewed"}},
        {"name": "fmt-a", "description": "format citations", "source": {"repo": "o/fmt-a"}},
    ]
    (tmp_path / "cli_meta.json").write_text(json.dumps(catalog), encoding="utf8")
    router = SkillRouter(index_dir=tmp_path)

    names = lambda results: [r["name"] for r in results]
    found = router.search("format citations", method="lexical", k=5, details=True)
    assert set(names(found)) == {"fmt-c", "fmt-d", "fmt-a"} and 0 not in {r["id"] for r in found}
    by_name = {r["name"]: r for r in found}
    assert by_name["fmt-c"]["safety"] == {"tier": "caution", "why": "Pipes an installer to the shell."}
    assert by_name["fmt-d"]["safety"] == {"tier": "unreviewed"}
    assert "safety" not in by_name["fmt-a"]

    found = router.search("format citations", method="lexical", k=5, details=True, include_danger=True)
    assert {r["id"] for r in found} == {1, 2, 3, 4}
    assert next(r for r in found if r["id"] == 1)["safety"]["why"] == "Loads its steps from a remote page."
    brief = router.search("format citations", method="lexical", k=1, more=4, details=True, include_danger=True)
    assert {r.get("safety") for r in brief[1:] if r["id"] in (1, 2)} == {"danger", "caution"}

    assert router.describe(0) == {"id": 0, "name": "fmt-a", "safety": catalog[0]["safety"]}
    assert router.describe(2)["safety"]["basis"] == "model-full"
    assert [v.get("id") for v in router.variants("fmt-a")] == [4]


def test_describe_returns_schema_and_one_example(tmp_path):
    example = {"cli_row": 1, "cli_name": "paper", "query": "format refs.bib", "params": {"file": "refs.bib"}}
    router = metadata_router(tmp_path, [example])
    assert router.describe(1) == {"id": 1, "name": "paper", "description": "format citations",
                                  "source": {"repo": "owner/paper"}, "input_schema": {"type": "object"},
                                  "example": {"query": "format refs.bib", "params": {"file": "refs.bib"}}}
    assert "example" not in router.describe(0)
    with pytest.raises(ValueError):
        router.describe(2)


def test_missing_index_is_reported(tmp_path):
    with pytest.raises(RuntimeError, match="Index not found"):
        SkillRouter(index_dir=tmp_path).search("anything", method="lexical")


def test_extracted_triggers_are_keywords_but_not_evidence():
    from shaula.router.build_index import build_indices

    manifests = [{"name": "curated", "intent_triggers": ["analyze csv"]},
                 {"name": "scraped", "annotated": False, "intent_triggers": ["suite", "a single test failure"]}]
    model = MagicMock()
    model.encode.side_effect = [np.eye(3, dtype="float32"), np.zeros((0, 3), dtype="float32")]

    cli_index, cli_meta, trigger_index, trigger_meta, *_ = build_indices(manifests, model)

    assert cli_index.ntotal == 2
    assert [t["cli_name"] for t in trigger_meta] == ["curated"] and trigger_index.ntotal == 1
    assert cli_meta[1]["triggers"] == ["suite", "a single test failure"]


def test_example_values_are_not_passed_off_as_the_callers():
    example = {"query": "把 movie.hevc 轉成 H.264 輸出 out.mp4，品質 23",
               "params": {"input": "movie.hevc", "output": "out.mp4", "codec": "libx264", "crf": 23,
                          "overwrite": True}}
    params, missing = _reuse_params(example, "把 holiday.mov 轉成 H.264 輸出 out.mp4")
    assert missing == ["input", "crf"]
    assert params == {"output": "out.mp4", "codec": "libx264", "overwrite": True}
    assert _reuse_params({"params": {"file": "a.csv"}}, "anything") == ({"file": "a.csv"}, [])


def test_mcp_tools_search_and_describe(tmp_path):
    pytest.importorskip("mcp")
    from shaula.router.mcp_server import build, preload

    router = metadata_router(tmp_path)
    server = build(router)

    async def run(server):
        names = sorted(tool.name for tool in await server.list_tools())
        described = await server.call_tool("get_skill", {"id": 1})
        return names, described

    names, described = asyncio.run(run(server))
    assert names == ["get_skill", "list_variants", "search_skills"]
    assert "owner/paper" in json.dumps(described, default=str)

    problem = preload(router)   # this folder has metadata but no vector index
    assert "Index not found" in problem and "restart" in problem
    with pytest.raises(Exception, match="Index not found"):
        asyncio.run(run(build(router, problem)))


def test_thin_skills_and_copies_are_unlisted_but_annotated_ones_stay():
    from shaula.router.unlisted import select

    long = "x" * 80
    rows = [("pdf", long, False, 5), ("pdf", long, False, 900), ("pdf", long, False, 40),
            ("pdf", "short", False, 9999), ("pdf", "short", True, 1), ("other", long, False, 0)]
    same, different, third = [1.0, 0, 0], [0, 1.0, 0], [0, 0, 1.0]
    vectors = np.array([same, same, different, same, third, same], dtype="float16")

    keep, dropped = select(rows, vectors)

    assert dropped == {0: ("copy", 1), 3: ("thin", None)}   # 1 has the most stars; 2 reads differently
    assert keep.tolist() == [False, True, True, False, True, True]
    assert select(rows, None)[1] == {3: ("thin", None)}     # no vectors: nothing is called a copy


def test_variants_list_listed_and_unlisted_skills_by_stars(tmp_path):
    from shaula.router import unlisted

    router = metadata_router(tmp_path)
    fork = {"name": "Paper", "description": "format citations", "source": {"repo": "fork/paper", "stars": 7,
                                                                             "raw_url": "https://x/SKILL.md"}}
    unlisted.save(tmp_path / unlisted.FILE_NAME, [(fork, "copy", 1)])

    assert router.variants("PAPER") == [
        {"name": "Paper", "description": "format citations", "listed": False, "reason": "copy", "copy_of": 1,
         "source": fork["source"]},
        {"id": 1, "name": "paper", "description": "format citations", "listed": True,
         "source": {"repo": "owner/paper"}}]
    assert router.variants("nothing") == []


def test_user_skill_is_added_from_a_file_or_the_unlisted_list_and_searched(tmp_path):
    from shaula.router import unlisted, user_skills
    from test_router import _make_mock_router

    skill = tmp_path / "invoice" / "SKILL.md"
    skill.parent.mkdir()
    skill.write_text(chr(10).join(["---", "name: invoice", "description: >", "  Turn a quote into",
                                   "  an invoice", "---", "body"]), encoding="utf8")
    users = tmp_path / "users"
    user_skills.add(user_skills.read(str(skill.parent)), ["quote to invoice"], users)
    thin = {"name": "tiny", "description": "x", "source": {"raw_url": "https://x/tiny/SKILL.md"}}
    unlisted.save(tmp_path / unlisted.FILE_NAME, [(thin, "thin", None)])
    user_skills.add(user_skills.read("https://x/tiny/SKILL.md", tmp_path), directory=users)   # no download

    loaded = user_skills.load(users)
    assert [(s["name"], s["description"], s["triggers"]) for s in loaded] == [
        ("invoice", "Turn a quote into an invoice", ["quote to invoice"]), ("tiny", "x", [])]

    router = _make_mock_router()
    router._user_dir = users
    router._add_user_skills()
    match, miss = np.array([1, 0, 0, 0], dtype="float32"), np.array([0, 1, 0, 0], dtype="float32")
    router._user_vectors = [(match, match[None], match), (miss, np.zeros((0, 4), dtype="float32"), miss)]
    router._model.encode.return_value = match[None]
    router._prepare_names()

    found = router.search("make an invoice from this quote", method="dense", details=True)
    assert found[0]["name"] == "invoice" and found[0]["user"] is True and found[0]["id"] == 3
    assert router.describe(3)["name"] == "invoice"
    # The keyword index is a file without user skills; it must not outvote one that fits.
    router._lexical_index = MagicMock(search=MagicMock(return_value=[1, 0, 2]))
    assert router.search("make an invoice from this quote", details=True)[0]["name"] == "invoice"


def test_adding_a_skill_again_keeps_its_phrases_and_missing_lists_the_bare_ones(tmp_path, capsys, monkeypatch):
    from shaula.router import user_skills

    users = tmp_path / "users"
    user_skills.add({"name": "invoice", "description": "Turn a quote into an invoice"}, ["quote to invoice"], users)
    user_skills.add({"name": "bare", "description": "No phrases yet"}, directory=users)
    user_skills.add({"name": "invoice", "description": "Turn a quote into an invoice"},
                    ["報價單轉發票", "quote to invoice", "  "], users)
    assert user_skills.find("invoice", users)["triggers"] == ["quote to invoice", "報價單轉發票"]

    monkeypatch.setattr("sys.argv", ["shaula-add", "bare", "--trigger", "first phrase", "--user-dir", str(users)])
    user_skills.main()                                         # by name: no file or URL needed
    assert user_skills.find("bare", users)["triggers"] == ["first phrase"]
    user_skills.add({"name": "later", "description": "d"}, directory=users)
    capsys.readouterr()
    monkeypatch.setattr("sys.argv", ["shaula-add", "--missing", "--user-dir", str(users)])
    user_skills.main()
    assert [s["name"] for s in json.loads(capsys.readouterr().out)] == ["later"]


def test_a_skill_without_phrases_competes_on_its_own_similarity():
    from test_router import _make_mock_router

    router = _make_mock_router()
    router._trigger_by_row = {1: [0]}
    router._maxsim = lambda row, vec: 0.5 if row == 1 else 0.0
    plain = router._semantic_score(0, 0.8, None, {}, set())[1]
    annotated = router._semantic_score(1, 0.8, None, {}, set())[1]
    assert plain == pytest.approx(0.8)                      # not 0.7 * 0.8 + 0.3 * 0
    assert annotated == pytest.approx(0.7 * 0.8 + 0.3 * 0.5)


def test_a_search_hands_a_skill_without_phrases_its_handicap_and_a_route_does_not():
    import numpy as np
    from shaula.router import router as module
    from test_router import _make_mock_router

    router = _make_mock_router()
    router._trigger_by_row = {0: [0]}                      # csv-stat has a written phrase
    router._maxsim = lambda row, vec: 0.90 if row == 0 else 0.0
    router._cli_index.search.return_value = (np.array([[0.90, 0.89, 0.50]], dtype="float32"), np.array([[0, 1, 2]]))
    with_phrase = router._semantic_score(0, 0.90, None, {}, set())[1]
    without = router._semantic_score(1, 0.89, None, {}, set())[1]
    assert (with_phrase, without) == (pytest.approx(0.90), pytest.approx(0.89))
    assert router._semantic_score(1, 0.89, None, {}, set(), module._NO_PHRASE_HANDICAP)[1] == pytest.approx(0.91)
    # An example counts as a phrase: a skill matched on one is not handed anything.
    assert router._semantic_score(1, 0.89, None, {1: 0.5}, set(), module._NO_PHRASE_HANDICAP)[1] == pytest.approx(0.89)
    # No word of the request is in any name or description, so meaning alone orders these.
    assert router.search("zzqq", k=1, method="dense")[0]["name"] == "csv-stat"
    assert router.search("zzqq", k=1)[0]["name"] == "term-plot"
    assert router.route("zzqq")["cli"] == "csv-stat"       # its confidence is the plain score
