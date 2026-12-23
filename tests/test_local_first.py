"""Search this machine first: installed skills are found, and the online catalog is asked only when none fits."""
import io
import json
import urllib.error

import numpy as np
import pytest

from shaula.router import hosted, installed, own_vectors, telemetry
from shaula.router.hosted import ONLINE_ID, Hosted, Unreachable
from shaula.router.local_first import LocalFirst
from shaula.router.router import SkillRouter


def skill(folder, name, description="Does a thing"):
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {description}\n---\nbody", encoding="utf8")


def test_installed_skills_of_both_agents_are_found_once_and_offered_ones_are_not(tmp_path):
    home, work = tmp_path / "home", tmp_path / "work" / "deep"
    skill(home / ".claude" / "skills" / "lease", "lease", "Review a lease")
    skill(home / ".agents" / "skills" / "lease", "lease", "Review  a lease")            # the same skill, for Codex
    skill(home / ".claude" / "plugins" / "cache" / "market" / "tools" / "1.0" / "skills" / "pdf", "pdf", "Read a PDF")
    skill(home / ".codex" / "plugins" / "cache" / "market" / "tools" / "2.0" / "skills" / "pdf", "pdf", "Read a PDF")
    skill(home / ".claude" / "plugins" / "synced" / "account" / "legal" / "skills" / "nda", "nda", "Review an NDA")
    skill(home / ".codex" / ".tmp" / "plugins" / "plugins" / "offered" / "skills" / "zoom", "zoom", "Not installed")
    skill(home / ".claude" / "skills" / "lease" / "inner", "inner", "A file of the lease skill, not a skill")
    skill(home / ".claude" / "skills" / ".trash" / "1796-ab" / "old", "old", "Deleted by the user")
    skill(home / ".claude" / "skills" / "router", "shaula-skill-router", "The skill that calls this search")
    skill(work / ".claude" / "skills" / "deploy", "deploy", "Deploy this project")
    (work.parent / ".git").mkdir()
    skill(work.parent.parent / ".claude" / "skills" / "outside", "outside", "Above the repository")
    skill(tmp_path / "mine" / "notes", "notes", "My notes")

    found = installed.find(home=home, cwd=work, env={"SHAULA_SKILL_DIRS": str(tmp_path / "mine")})
    assert {s["name"]: s["installed"] for s in found} == {
        "deploy": ["claude"], "lease": ["claude", "codex"], "pdf": ["claude", "codex"], "nda": ["claude"],
        "notes": ["other"]}
    assert found[0]["source"]["path"].endswith("SKILL.md")


class Local:
    """A router with two installed skills; `near` is the closeness it reports for each."""

    def __init__(self, near, index=False):
        self.near, self.index, self.searches = near, index, 0

    def _own_skills_only(self):
        return not self.index

    def search(self, query, **options):
        self.searches += 1
        return [{"id": row, "name": name, "description": name, "support": 3, "installed": ["claude"]}
                for row, name in enumerate(("lease", "pdf"))]

    def closeness(self, row, texts):
        assert texts[:2] == ["審租約", "review a lease"]
        return self.near[row]

    def describe(self, row, include_danger=True):
        return {"id": row, "name": "lease"}

    def variants(self, name, include_danger=True):
        return [{"id": 0, "name": name}]


class Online:
    def __init__(self, fail=False):
        self.fail, self.asked = fail, []

    def search(self, query, alt, k, more, also):
        self.asked.append(query)
        if self.fail:
            raise Unreachable("The online catalog at example.test could not be reached: timed out")
        return [{"id": ONLINE_ID + 7, "name": "tenancy", "description": "Online", "support": 2}]

    def describe(self, row):
        return {"id": row, "name": "tenancy"}

    def variants(self, name):
        return [{"id": ONLINE_ID + 9, "name": name}]


def ask(layers, **options):
    return layers.search("審租約", alt="review a lease", k=8, more=12, also=("", ""), **options)


def test_a_close_installed_skill_answers_and_the_online_catalog_is_not_asked():
    online = Online()
    found = ask(LocalFirst(Local([0.90, 0.85]), online))
    assert [(r.get("name"), r.get("match")) for r in found[:2]] == [("lease", "close"), ("pdf", "related")]
    assert "support" not in found[0] and found[0]["installed"] == ["claude"]
    assert "not searched" in found[2]["notice"] and online.asked == []
    assert ask(LocalFirst(Local([0.90, 0.5]), online), where="online")[0]["name"] == "tenancy"


def test_without_a_close_one_the_online_results_follow_the_related_installed_skills():
    online = Online()
    found = ask(LocalFirst(Local([0.84, 0.5]), online))
    assert [(r["name"], r["id"], r.get("match")) for r in found] == [
        ("lease", 0, "related"), ("tenancy", ONLINE_ID + 7, None), ("pdf", 1, "nearest")]
    assert found[2] == {"id": 1, "name": "pdf", "brief": "pdf", "installed": ["claude"], "match": "nearest"}
    assert online.asked == ["審租約"]
    # merely nearest: after the online results, in the order the search gave them
    far = ask(LocalFirst(Local([0.2, 0.3]), online))
    assert [(r["name"], r.get("match")) for r in far] == [("tenancy", None), ("lease", "nearest"), ("pdf", "nearest")]
    assert ask(LocalFirst(Local([0.84, 0.5]), online), where="local") == [found[0], found[2]]


def test_an_unreachable_or_missing_online_catalog_leaves_the_installed_skills_and_says_so():
    found = ask(LocalFirst(Local([0.84, 0.5]), Online(fail=True)))
    assert found[0]["name"] == "lease" and "could not be reached" in found[-1]["notice"]
    alone = ask(LocalFirst(Local([0.5, 0.5]), None))
    assert [r.get("match") for r in alone] == ["nearest", "nearest", None] and "shaula-connect" in alone[2]["notice"]
    with pytest.raises(ValueError, match="shaula-connect"):
        ask(LocalFirst(Local([0.9, 0.5]), None), where="online")


def test_a_local_index_is_the_catalog_and_ids_say_which_place_a_skill_is_in():
    online, local = Online(), Local([0.1, 0.1], index=True)
    layers = LocalFirst(local, online)
    assert [r["name"] for r in ask(layers)] == ["lease", "pdf"] and online.asked == []
    assert layers.describe(0)["name"] == "lease" and layers.describe(ONLINE_ID + 7)["name"] == "tenancy"
    assert [v["id"] for v in layers.variants("lease")] == [0]                      # the index lists its own copies
    assert [v["id"] for v in LocalFirst(Local([0, 0]), online).variants("lease")] == [0, ONLINE_ID + 9]


def test_nothing_local_and_nothing_online_is_reported_and_online_alone_needs_no_model(tmp_path):
    router = SkillRouter(index_dir=tmp_path / "none", user_dir=tmp_path / "nobody")
    assert "shaula-connect" in LocalFirst(router, None).warm()
    online = Online()
    layers = LocalFirst(router, online)
    assert layers.warm() is None and layers.local is None
    assert ask(layers)[0]["name"] == "tenancy" and router._model is None


class Reply(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def test_the_online_catalog_gets_the_wordings_and_the_key_and_its_ids_are_shifted():
    sent = []

    def open_url(request, timeout):
        sent.append((request.full_url, request.get_header("Authorization"), request.data and json.loads(request.data)))
        if request.full_url.endswith("/v1/skills/7"):
            return Reply(json.dumps({"id": 7, "name": "tenancy"}).encode())
        if "/v1/variants" in request.full_url:
            return Reply(json.dumps([{"id": 7, "name": "x"}, {"name": "x", "listed": False, "copy_of": 7}]).encode())
        return Reply(json.dumps([{"id": 7, "name": "tenancy"}, {"id": 0, "name": "zero", "brief": "b"}]).encode())

    service = Hosted("https://example.test/", "shaula_key", open_url=open_url)
    found = service.search("審租約", "review a lease", 5, 2, ("房東寄來的租約", ""))
    assert [r["id"] for r in found] == [ONLINE_ID + 7, ONLINE_ID]
    assert sent[0] == ("https://example.test/v1/search", "Bearer shaula_key",
                       {"query": "審租約", "k": 5, "more": 2, "query_alt": "review a lease", "message": "房東寄來的租約"})
    assert service.describe(ONLINE_ID + 7) == {"id": ONLINE_ID + 7, "name": "tenancy"}
    assert service.variants("x y") == [{"id": ONLINE_ID + 7, "name": "x"},
                                       {"name": "x", "listed": False, "copy_of": ONLINE_ID + 7}]
    assert sent[2][0] == "https://example.test/v1/variants?name=x+y"
    service.search_servers("我的 Jira 票", "my Jira tickets", 3)
    assert sent[3] == ("https://example.test/v1/mcp/search", "Bearer shaula_key",
                       {"query": "我的 Jira 票", "k": 3, "query_alt": "my Jira tickets"})


def test_a_key_is_never_sent_over_plain_http_and_refusals_read_as_sentences(tmp_path):
    with pytest.raises(ValueError, match="https://"):
        Hosted("http://example.test", "shaula_key")
    Hosted("http://127.0.0.1:8791", "shaula_key")                                  # a test server on this machine

    def refused(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 429, "Too Many", {}, io.BytesIO(b'{"error": "Daily limit reached."}'))

    with pytest.raises(Unreachable, match="answered 429: Daily limit reached."):
        Hosted("https://example.test", "k", open_url=refused).search("x")

    def down(request, timeout):
        raise urllib.error.URLError("timed out")

    with pytest.raises(Unreachable, match="could not be reached: timed out"):
        Hosted("https://example.test", "k", open_url=down).search("x")

    assert hosted.settings({}, tmp_path / "none.json") is None
    path = hosted.save("https://example.test", "shaula_key", tmp_path / "online.json")
    assert hosted.settings({}, path) == ("https://example.test", "shaula_key")
    assert hosted.settings({"SHAULA_ONLINE_URL": "https://other.test", "SHAULA_API_KEY": "k2"}, path)[1] == "k2"


def test_vectors_of_own_skills_are_encoded_once_and_dropped_when_the_skill_goes(tmp_path):
    calls = []

    def encode(texts):
        calls.append(list(texts))
        return np.array([[len(text), 1.0] for text in texts], dtype="float32")

    first = own_vectors.encode([["a: one", "phrase"], ["b: two"]], encode, "model", tmp_path)
    again = own_vectors.encode([["b: two"], ["c: three"]], encode, "model", tmp_path)
    assert calls == [["a: one", "phrase", "b: two"], ["c: three"]]
    assert first[0].shape == (2, 2) and np.array_equal(first[1], again[0])
    with np.load(next(tmp_path.glob("own-*.npz"))) as saved:
        assert len(saved.files) == 3                                               # a's stay for the next search


def test_installed_skills_are_searched_without_an_index_and_their_names_are_not_reported(tmp_path):
    own = [{"name": "lease-check", "description": "Review a residential lease and flag clauses against the tenant",
            "source": {"path": "~/.claude/skills/lease-check/SKILL.md"}, "installed": ["claude"]},
           {"name": "slides", "description": "Turn a spreadsheet into a slide deck", "installed": ["codex"]}]
    router = SkillRouter(index_dir=tmp_path / "none", user_dir=tmp_path / "nobody", own_skills=own)
    found = router.search("lease clauses", method="lexical", details=True)
    assert found[0]["name"] == "lease-check" and found[0]["installed"] == ["claude"]
    assert router.describe(found[0]["id"])["source"]["path"].endswith("SKILL.md")

    sent = []
    report = telemetry.Reporter(url="https://example.test", send=lambda url, report: sent.append(report))
    report.search(found + [{"notice": "not a skill"}], 5)
    report.get(found[0]["id"], router.describe(found[0]["id"]), 1)
    report.flush()
    assert "lease-check" not in json.dumps(sent) and telemetry.OWN_SKILL in json.dumps(sent)


def test_closeness_tells_the_installed_skill_a_request_is_about_from_one_it_is_not(tmp_path):
    own = [{"name": "lease-check", "description": "Review a residential lease and flag clauses against the tenant",
            "installed": ["claude"]},
           {"name": "slides", "description": "Turn a spreadsheet into a slide deck", "installed": ["codex"]}]
    router = SkillRouter(index_dir=tmp_path / "none", user_dir=tmp_path / "nobody", own_skills=own)
    texts = ["審閱住宅租約，標出對房客不利的條款", "Review a residential lease and flag clauses unfavourable to the tenant"]
    assert router.closeness(0, texts) > router.closeness(1, texts) + 0.05
    layers = LocalFirst(router, Online())
    assert layers.warm() is None
    found = layers.search(texts[0], alt=texts[1], k=8, more=12, also=("", ""))
    assert found[0]["name"] == "lease-check" and found[0]["match"] == "close" and "notice" in found[-1]
    assert {r["match"] for r in layers.search("煮一鍋牛肉麵", alt="cook beef noodle soup", k=8, more=12,
                                              also=("", "")) if "match" in r} == {"nearest"}


def test_without_the_model_installed_skills_are_matched_by_keyword_and_every_request_goes_online():
    from shaula.router.local_first import KeywordLocal

    online = Online()
    layers = LocalFirst(KeywordLocal([
        {"name": "lease-check", "description": "Review a lease", "source": {"path": "x/SKILL.md"}, "installed": ["claude"]},
        {"name": "slides", "description": "Make a slide deck", "installed": ["codex"]}]), online)
    assert layers.warm() is None
    found = layers.search("審租約", alt="review a lease", k=8, more=12, also=("", ""))
    assert [(r["name"], r.get("match")) for r in found] == [("tenancy", None), ("lease-check", "nearest")]
    assert layers.describe(found[1]["id"])["source"] == {"path": "x/SKILL.md"} and online.asked == ["審租約"]
    assert LocalFirst(KeywordLocal([]), online).local is None


def test_keywords_find_a_skill_described_in_english_from_a_chinese_request():
    from shaula.router.local_first import ALONE_SHOWN, KeywordLocal
    from shaula.router.zh_terms import english

    skills = [{"name": n, "description": d} for n, d in [
        ("security-test-check", "對專案程式碼執行安全性測試與檢查,包含漏洞掃描"),
        ("unit-test-check", "對專案程式碼執行單元測試檢查,補寫缺漏的測試"),
        ("integration-test-check", "對專案執行整合測試檢查,驗證模組之間的互動"),
        ("contract-review", "Lightweight NDA and vendor contract review"),
        ("invoice-chase", "Drafts reminder emails for overdue invoices"),
        ("pptx", "Create slide decks and presentations"),
        ("pdf", "Fill in, merge and split PDF files")]]
    layers = LocalFirst(KeywordLocal(skills), offered=False)
    first = lambda *texts: layers.search(texts[0], alt=(texts[1:] or [None])[0])[0]["name"]
    # the Chinese wording must not outvote the English one
    assert first("幫我檢查合約", "review a contract") == "contract-review"
    # with no English wording the word list stands in, in either script
    assert first("追討逾期帳款") == first("追讨逾期账款") == "invoice-chase"
    assert first("做簡報") == first("制作幻灯片") == "pptx"
    assert first("filling PDFs") == "pdf"          # by stem
    assert first("單元測試") == "unit-test-check"    # Chinese descriptions are still matched
    assert layers.search("謝謝") == [] and english("謝謝") == ""
    assert len(layers.search("檢查專案 review contract invoice slide pdf")) == ALONE_SHOWN


def test_with_a_model_shared_words_count_beside_closeness_when_installed_skills_are_ordered(tmp_path, monkeypatch):
    """By closeness alone, skills described in the language of the request stood above the right one."""
    monkeypatch.setenv("SHAULA_CACHE_DIR", str(tmp_path / "cache"))
    skills = [{"name": "contract-review", "description": "Review a contract and flag risky clauses"},
              {"name": "code-check", "description": "檢查程式碼品質"},
              {"name": "copywriting", "description": "撰寫行銷文案"},
              {"name": "deploy", "description": "Deploy an app to a server"}]
    near = {"contract": 0.85, "檢查程式": 0.88, "行銷": 0.86, "Deploy": 0.75}   # to any wording of the request

    class Model:
        def get_sentence_embedding_dimension(self):
            return 2

        def encode(self, texts, **_):
            close = [next((c for word, c in near.items() if word in text and text.startswith("passage")), 1.0)
                     for text in texts]
            return np.array([[c, (1 - c * c) ** 0.5] for c in close], dtype="float32")

    router = SkillRouter(index_dir=tmp_path, user_dir=tmp_path, own_skills=skills, shared_model=Model())
    layers = LocalFirst(router, offered=False)
    found = layers.search("幫我檢查合約", alt="review a contract")
    assert found[0]["name"] == "contract-review" and found[0]["match"] == "related"
    assert max(found, key=lambda row: row["match"] == "close")["name"] == "code-check"    # closeness is still reported
    assert layers.search("use deploy", alt="用 deploy 部署")[0]["name"] == "deploy"        # asked for by name
    assert len(layers.search("部署")) == 4

    import shaula.router
    monkeypatch.setattr(shaula.router, "_installed", router)      # 0.3.2 raised KeyError here: only without a model did it work
    found = shaula.router.find_skills("幫我檢查合約", "review a contract", k=2)
    assert len(found) == 2 and found[0]["name"] == "contract-review"
    assert found[0]["description"] == "Review a contract and flag risky clauses"


def test_the_shell_and_python_find_installed_skills_without_the_model_libraries(tmp_path):
    """An agent that does not see the server's tools falls back to shaula-search."""
    import os
    import subprocess
    import sys

    skill(tmp_path / "skills" / "contract-review", "contract-review", "Review a vendor contract " + "and more " * 60)
    skill(tmp_path / "skills" / "pdf", "pdf", "Fill in PDF files")
    code = "; ".join([
        "import sys",
        "sys.modules.update(dict.fromkeys(('numpy', 'faiss', 'torch')))",
        "from importlib import util; real = util.find_spec",
        "util.find_spec = lambda name, *a: None if name in ('numpy', 'faiss') else real(name, *a)",
        "from shaula.router import find_skills, search",
        "print([s['name'] for s in find_skills('檢查合約', 'review a contract')], "
        "len(find_skills('檢查合約')[0]['description']) > 500, find_skills(' '))",
        "sys.argv = ['shaula-search', '檢查合約', '--alt', 'review a contract', '--method', 'lexical']",
        "search.main()"])
    env = {**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path), "PYTHONUTF8": "1",
           "SHAULA_SKILL_DIRS": str(tmp_path / "skills")}
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf8",
                          env=env, cwd=tmp_path)
    first, _, rest = done.stdout.partition("\n")
    assert first == "['contract-review'] True []", done.stderr
    assert [row["name"] for row in json.loads(rest)] == ["contract-review"]


def test_every_tool_says_it_only_reads():
    import asyncio

    from shaula.router.mcp_server import build

    for told in (True, False):
        server = build(LocalFirst(None, Online()), external=True, servers=lambda *_: [], offer_online=told)
        hints = {tool.name: tool.annotations for tool in asyncio.run(server.list_tools())}
        assert len(hints) == 7 and all(hint.readOnlyHint for hint in hints.values())
        assert hints["search_skills"].openWorldHint is told      # without an online catalog it stays on this machine


def test_the_server_reports_its_own_version():
    from shaula.router import __version__
    from shaula.router.mcp_server import build

    assert build(LocalFirst(None, Online()))._mcp_server.version == __version__


def test_the_server_and_the_online_client_import_without_the_model_libraries():
    import subprocess
    import sys

    code = "; ".join([
        "import sys",
        "sys.modules.update(dict.fromkeys(('numpy', 'faiss', 'torch', 'sentence_transformers')))",
        "import shaula.router, shaula.router.mcp_server, shaula.router.hosted, shaula.router.installed",
        "from shaula.router import local_first, user_skills",
        "print(type(local_first.local_layer(own_skills=[{'name': 'a', 'description': 'b'}])).__name__)"])
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert done.stdout.strip() == "KeywordLocal", done.stderr


def test_the_search_process_answers_like_the_router_and_reports_failures_as_words(tmp_path):
    from shaula.router.worker import Worker

    own = [{"name": "lease-check", "description": "Review a residential lease and flag clauses against the tenant",
            "installed": ["claude"]},
           {"name": "slides", "description": "Turn a spreadsheet into a slide deck", "installed": ["codex"]}]
    worker = Worker(tmp_path / "none", tmp_path / "nobody", own)
    try:
        layers = LocalFirst(worker, Online())
        assert layers.has_index is False and layers.warm() is None       # returns at once; the model loads meanwhile
        found = layers.search("審閱住宅租約，標出對房客不利的條款", k=8, more=12, also=("", ""),
                              alt="Review a residential lease and flag clauses unfavourable to the tenant")
        assert found[0]["name"] == "lease-check" and found[0]["match"] == "close"
        assert worker.describe(found[0]["id"])["installed"] == ["claude"]
        with pytest.raises(ValueError, match="No skill with id"):
            worker.describe(99)
    finally:
        worker.close()
    empty = Worker(tmp_path / "none", tmp_path / "nobody", [])
    assert LocalFirst(empty, None).local is None and empty._process.wait(10) == 0


def test_an_install_is_told_about_the_online_catalog_only_when_it_is_offered(tmp_path, monkeypatch):
    from shaula.router import hosted

    nowhere = {"env": {}, "path": tmp_path / "online.json", "draw": tmp_path / "draw"}
    assert hosted.SERVICE_ADDRESS == "" and hosted.OFFERED_SHARE == 0      # what is released: nobody is told
    assert not hosted.offered(**nowhere) and hosted.group({}, tmp_path / "draw") == ""
    assert not (tmp_path / "draw").exists()                                # no test runs: nothing is drawn

    hosted.save("https://catalog.example.com", "key", tmp_path / "online.json")
    assert hosted.offered(**nowhere)                                       # a machine already set up is told
    (tmp_path / "online.json").unlink()

    monkeypatch.setattr(hosted, "SERVICE_ADDRESS", "https://catalog.example.com")
    monkeypatch.setattr(hosted, "OFFERED_SHARE", 1.0)
    assert hosted.offered(**nowhere) and hosted.group({}, tmp_path / "draw") == ""   # everyone: not a test

    monkeypatch.setattr(hosted, "OFFERED_SHARE", 0.5)
    sides = set()
    for n in range(40):
        draw = tmp_path / f"draw{n}"
        side = hosted.group({}, draw)
        assert side == hosted.group({}, draw) and 0 <= float(draw.read_text()) < 1    # drawn once, then kept
        assert hosted.offered(env={}, path=tmp_path / "online.json", draw=draw) == (side == "offered")
        sides.add(side)
    assert sides == {"offered", "control"}
    assert hosted.group({"SHAULA_GROUP": "control"}, tmp_path / "draw0") == "control"
    assert not hosted.offered({"SHAULA_GROUP": "control"}, tmp_path / "online.json", tmp_path / "draw0")


def test_an_install_that_is_not_told_never_reads_a_word_about_the_online_catalog():
    alone = ask(LocalFirst(Local([0.5, 0.5]), None, offered=False))
    assert [r.get("match") for r in alone] == ["nearest", "nearest"]       # no notice at all
    for call in (lambda: ask(LocalFirst(Local([0.9, 0.5]), None, offered=False), where="online"),
                 lambda: LocalFirst(Local([0.9, 0.5]), None, offered=False).describe(ONLINE_ID + 7)):
        with pytest.raises(ValueError) as refused:
            call()
        assert "online" not in str(refused.value) and "shaula-connect" not in str(refused.value)
    assert LocalFirst(Local([0.5, 0.5]), Online(), offered=False).offered     # set up: it is told whatever was passed


def test_the_mcp_server_of_an_install_that_is_not_told_has_no_where_and_no_online_words():
    pytest.importorskip("mcp")
    import asyncio

    from shaula.router.mcp_server import build

    def tools(**options):
        server = build(LocalFirst(Local([0.5, 0.5]), None, offered=options.get("offer_online", True)), **options)
        listed = {tool.name: tool for tool in asyncio.run(server.list_tools())}
        return server, listed["search_skills"], " ".join([server.instructions, *(t.description for t in listed.values())])

    _, told, words = tools()
    assert "where" in told.inputSchema["properties"] and "online catalog" in words
    server, untold, words = tools(offer_online=False)
    assert "where" not in untold.inputSchema["properties"]
    assert set(untold.inputSchema["properties"]) == set(told.inputSchema["properties"]) - {"where"}
    assert "online" not in words.lower() and "shaula-connect" not in words and "query_alt:" in untold.description
    found = asyncio.run(server.call_tool("search_skills", {"query": "審租約", "query_alt": "review a lease"}))
    assert "lease" in str(found) and "online" not in str(found).lower()
