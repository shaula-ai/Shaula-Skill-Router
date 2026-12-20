"""The hosted server: keys, the daily limit, what the counters keep, and the MCP endpoint."""
import json

import pytest

pytest.importorskip("mcp")
pytest.importorskip("httpx")
from starlette.testclient import TestClient  # noqa: E402

from shaula.router.online import Store, _sender, build_app  # noqa: E402

QUERY = "房東寄來的租約有二十頁"
MESSAGE = "我看不出哪些條款對我不利"
MCP_HEADERS = {"Accept": "application/json, text/event-stream"}


class Router:
    def __init__(self):
        self.calls = []

    def search(self, query, **options):
        self.calls.append((query, options))
        if query == "nothing":
            return []
        return [{"id": 3, "name": "lease-review", "description": "Review a lease", "support": 2},
                {"id": 4, "name": "contract", "brief": "Review a contract"}]

    def describe(self, row, include_danger=True):
        assert include_danger is False
        return {"id": row, "name": "lease-review", "category": "legal"}

    def variants(self, name, include_danger=True):
        assert include_danger is False
        return []

    def names(self):
        return {"lease-review", "pdf-to-markdown"}


@pytest.fixture
def served(tmp_path):
    store, router = Store(tmp_path), Router()
    keys = {"user": store.add_key("someone", 3), "admin": store.add_key("owner", 100, admin=True)}
    with TestClient(build_app(router, store), base_url="http://127.0.0.1:8765") as client:
        yield client, router, keys, tmp_path


def auth(key):
    return {"Authorization": f"Bearer {key}"}


def tool(client, key, name, arguments):
    reply = client.post("/mcp", headers={**MCP_HEADERS, **auth(key)}, json={
        "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}})
    assert reply.status_code == 200, reply.text
    return reply.json()["result"]


def test_only_health_answers_without_a_key(served):
    client, router, keys, _ = served
    assert client.get("/health").json() == {"ok": True}
    for headers in ({}, auth("shaula_wrong"), {"Authorization": keys["user"]}):
        assert client.post("/v1/search", headers=headers, json={"query": "x"}).status_code == 401
        assert client.post("/mcp", headers={**MCP_HEADERS, **headers}, json={}).status_code == 401
    assert router.calls == []


def test_search_and_fetch_are_counted_without_the_query(served):
    client, router, keys, folder = served
    found = client.post("/v1/search", headers=auth(keys["user"]),
                        json={"query": QUERY, "query_alt": "review a lease", "message": MESSAGE})
    assert found.status_code == 200 and [r["id"] for r in found.json()] == [3, 4]
    assert router.calls[0] == (QUERY, {"alt": "review a lease", "k": 8, "details": True, "more": 12,
                                       "include_danger": False, "also": [MESSAGE]})
    assert client.get("/v1/skills/3", headers=auth(keys["user"])).json()["name"] == "lease-review"
    assert client.post("/v1/search", headers=auth(keys["user"]), json={"query": "nothing"}).json() == []

    stats = client.get("/v1/stats", headers=auth(keys["admin"])).json()
    assert stats["searches"] == {"with results": 1, "no result": 1}
    assert stats["language"] == {"zh": 1, "other": 1}
    assert stats["shown"] == {"legal": 1} and stats["used"] == {"legal": 1}
    assert sum(stats["search_ms"].values()) == 2 and stats["calls"] == 3 and stats["active_keys"] == 1
    assert client.get("/v1/stats", headers=auth(keys["user"])).status_code == 403

    written = b"".join(p.read_bytes() for p in folder.iterdir() if p.is_file())
    for secret in (QUERY, "review a lease", MESSAGE, keys["user"], keys["admin"], "testclient"):
        assert secret.encode() not in written and secret.encode("utf-16-le") not in written


def test_a_key_stops_at_its_daily_limit_on_both_paths(served):
    client, router, keys, _ = served
    for _ in range(2):
        assert client.post("/v1/search", headers=auth(keys["user"]), json={"query": "x"}).status_code == 200
    third = tool(client, keys["user"], "search_skills", {"query": "x", "include_danger": True})
    assert not third.get("isError") and "lease-review" in json.dumps(third)
    assert router.calls[-1][1]["include_danger"] is False      # a hosted search never shows danger
    refused = client.post("/v1/search", headers=auth(keys["user"]), json={"query": "x"})
    assert refused.status_code == 429 and "Daily limit of 3" in refused.json()["error"]
    assert not tool(client, keys["admin"], "list_variants", {"name": "x"}).get("isError")
    over = tool(client, keys["user"], "get_skill", {"id": 3})
    assert over["isError"] and "Daily limit" in json.dumps(over)
    assert len(router.calls) == 3


def test_bad_requests_are_refused_before_they_are_charged(served):
    client, router, keys, _ = served
    for body in ({}, {"query": " "}, {"query": "x", "k": 0}, {"query": "x", "more": "2"}, ["x"]):
        assert client.post("/v1/search", headers=auth(keys["user"]), json=body).status_code == 400
    assert client.get("/v1/stats", headers=auth(keys["admin"])).json()["calls"] == 0


def test_a_server_without_an_index_says_so(tmp_path):
    store = Store(tmp_path)
    key = store.add_key("someone", 3)
    with TestClient(build_app(Router(), store, "Index not found."), base_url="http://127.0.0.1:8765") as client:
        assert client.get("/health").json() == {"ok": False, "problem": "Index not found."}
        assert client.post("/v1/search", headers=auth(key), json={"query": "x"}).status_code == 503


def test_in_the_test_phase_searches_are_kept_without_the_key(tmp_path):
    store, router = Store(tmp_path, keep_days=180), Router()
    key = store.add_key("someone-identifiable", 100)
    with TestClient(build_app(router, store), base_url="http://127.0.0.1:8765") as client:
        client.post("/v1/search", headers=auth(key), json={"query": QUERY, "query_alt": "review a lease",
                                                          "message": MESSAGE})
        client.get("/v1/skills/3", headers=auth(key))
        tool(client, key, "search_skills", {"query": "lease clauses", "query_alt": "租約條款"})
        tool(client, key, "get_skill", {"id": 9})          # not among that search's results: no rank

    kept = store.export_searches()
    assert [s["query"] for s in kept] == [QUERY, "lease clauses"]
    assert kept[0]["query_alt"] == "review a lease" and kept[0]["message"] == MESSAGE
    assert "message_alt" not in kept[0] and kept[1]["query_alt"] == "租約條款"
    assert kept[0]["results"] == [[3, "lease-review"]]        # brief entries are not kept
    assert kept[0]["opened"] == [{"id": 3, "name": "lease-review", "rank": 1}] and kept[1]["opened"] == []

    written = b"".join(p.read_bytes() for p in tmp_path.iterdir() if p.is_file())
    for secret in (key, "testclient", "127.0.0.1"):
        assert secret.encode() not in written
    with store._lock:
        tables = store._db.execute("SELECT sql FROM sqlite_master WHERE name IN ('searches', 'opened')").fetchall()
    assert "hash" not in json.dumps(tables) and "name TEXT, rank" in json.dumps(tables)


def test_kept_searches_are_deleted_after_their_days(tmp_path):
    store = Store(tmp_path, keep_days=30)
    with store._lock, store._db:
        store._db.execute("INSERT INTO searches (day, texts, results, ms) VALUES ('2000-01-01', '{}', '[]', 1)")
    store.keep_search(None, {"query": "new"}, [], 5)
    assert [s["query"] for s in store.export_searches()] == ["new"]
    assert Store(tmp_path / "off").keep_days == 0         # off unless the operator turns it on


def test_free_keys_need_accepted_terms_carry_no_name_and_are_capped(tmp_path):
    store, router = Store(tmp_path), Router()
    with TestClient(build_app(router, store), base_url="http://127.0.0.1:8765") as closed:
        assert closed.post("/v1/signup", json={"accept_terms": True}).status_code == 401   # off by default
    app = build_app(router, store, signup_daily=50, signups_per_hour=2, terms_url="https://example.com/terms")
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        refused = client.post("/v1/signup", json={})
        assert refused.status_code == 400 and "https://example.com/terms" in refused.json()["error"]
        first = client.post("/v1/signup", json={"accept_terms": True}).json()
        second = client.post("/v1/signup", json={"accept_terms": True}).json()
        assert (first["label"], second["label"], first["daily"]) == ("free-000001", "free-000002", 50)
        assert client.post("/v1/signup", json={"accept_terms": True}).status_code == 429
        assert client.post("/v1/search", headers=auth(first["key"]), json={"query": "x"}).status_code == 200
    written = b"".join(p.read_bytes() for p in tmp_path.iterdir() if p.is_file())
    assert first["key"].encode() not in written and b"testclient" not in written


def reporting(tmp_path, **options):
    store = Store(tmp_path, report_days=180, **options)
    return store, TestClient(build_app(Router(), store), base_url="http://127.0.0.1:8765")


def test_usage_reports_need_no_key_and_keep_only_catalog_names(tmp_path):
    store, client = reporting(tmp_path)
    with client:
        sent = [{"event": "search", "version": "0.3.0", "ms": 40, "query": QUERY,
                 "results": ["lease-review", "(own skill)", MESSAGE]},
                {"event": "get", "version": "0.3.0", "ms": 3, "skill": "Lease-Review", "rank": 1},
                {"event": "get", "version": "0.3.0", "ms": 5, "skill": "my private helper"},
                {"event": "search", "version": "0.3.0", "ms": 90, "results": []}]
        for report in sent:
            assert client.post("/v1/report", json=report).json() == {"ok": True}
        stats = client.get("/v1/stats", headers=auth(store.add_key("owner", 10, admin=True))).json()["reports"]
    day = next(iter(stats["daily"].values()))
    assert day == {"search": 2, "no result": 1, "get": 2}
    assert dict((n, c) for n, c in stats["shown"]) == {"lease-review": 1, "(own skill)": 1, "(unknown)": 1}
    assert sorted(stats["opened"]) == [["(unknown)", 1, None], ["Lease-Review", 1, 1.0]]
    assert stats["rank"] == {"not in results": 1, "1": 1}
    assert stats["ms"]["search"] == {"n": 2, "median": 90, "p95": 90} and stats["versions"] == {"0.3.0": 4}
    written = b"".join(p.read_bytes() for p in tmp_path.iterdir() if p.is_file())
    for secret in (QUERY, MESSAGE, "my private helper", "testclient", "127.0.0.1"):
        assert secret.encode() not in written and secret.encode("utf-16-le") not in written


def test_bad_or_too_many_reports_are_refused(tmp_path, monkeypatch):
    monkeypatch.setattr("shaula.router.online.REPORTS_PER_ADDRESS", 2)
    store, client = reporting(tmp_path)
    with client:
        for body in ({"event": "open", "ms": 1}, {"event": "search", "ms": "1"}, {"event": "get", "ms": 1, "rank": 0},
                     {"event": "search", "ms": 1, "results": "lease-review"}, {"event": "get", "ms": 1, "skill": 7},
                     {"event": "search", "ms": 1, "version": "0.3.0; drop"}, ["x"]):
            assert client.post("/v1/report", json=body).status_code == 400
        big = {"event": "search", "ms": 1, "results": ["x" * 100] * 50}
        assert client.post("/v1/report", json=big).status_code == 413
        ok = {"event": "search", "ms": 1, "results": []}
        assert [client.post("/v1/report", json=ok).status_code for _ in range(3)] == [200, 200, 429]
    with store._lock:
        assert store._db.execute("SELECT COUNT(*) FROM reports").fetchone()[0] == 2


def test_the_sender_is_the_address_the_local_proxy_saw():
    headers = [(b"x-forwarded-for", b"10.0.0.9, 203.0.113.5")]
    assert _sender({"client": ("127.0.0.1", 5), "headers": headers}) == "203.0.113.5"
    assert _sender({"client": ("198.51.100.1", 5), "headers": headers}) == "198.51.100.1"   # not our proxy
    assert _sender({"client": ("127.0.0.1", 5), "headers": []}) == "127.0.0.1"


def test_reports_are_closed_unless_kept_and_deleted_after_their_days(tmp_path):
    with TestClient(build_app(Router(), Store(tmp_path / "off")), base_url="http://127.0.0.1:8765") as client:
        assert client.post("/v1/report", json={"event": "search", "ms": 1}).status_code == 401
    store = Store(tmp_path, report_days=30)
    with store._lock, store._db:
        store._db.execute("INSERT INTO reports VALUES ('2000-01-01', 'search', '', 1, '[]', NULL, NULL, NULL)")
    store.add_report(("search", "", 2, [], None, None), "198.51.100.1")
    with store._lock:
        assert store._db.execute("SELECT day FROM reports").fetchall() != [("2000-01-01",)]
        assert store._db.execute("SELECT COUNT(*) FROM reports").fetchone()[0] == 1


def test_what_the_client_sends_is_what_the_server_accepts(tmp_path):
    from shaula.router.telemetry import Reporter
    sent = []
    reporter = Reporter(url="http://example.invalid/v1/report", send=lambda url, report: sent.append(report))
    reporter.search([{"id": 3, "name": "lease-review"}, {"id": 99, "name": "mine", "user": True}], 12.4)
    reporter.get(3, {"id": 3, "name": "lease-review"}, 1.2)
    reporter.flush()
    store, client = reporting(tmp_path)
    with client:
        assert [client.post("/v1/report", json=r).status_code for r in sent] == [200, 200]
    with store._lock:
        rows = store._db.execute("SELECT event, results, skill, rank FROM reports").fetchall()
    assert rows == [("search", '["lease-review", "(own skill)"]', None, None), ("get", None, "lease-review", 1)]


def test_the_dashboard_page_holds_no_data_and_writes_only_text(served):
    client, router, keys, _ = served
    page = client.get("/dashboard")
    assert page.status_code == 200 and "text/html" in page.headers["content-type"]
    assert page.headers["cache-control"] == "no-store" and "default-src 'self'" in page.headers["content-security-policy"]
    assert "innerHTML" not in page.text and "sessionStorage" in page.text and "/v1/stats" in page.text
    stats = client.get("/v1/stats", headers=auth(keys["admin"])).json()
    assert stats["hosted"]["search_ms"] == {"n": 0, "median": None, "p95": None} and "reports" in stats

class Servers:
    def __init__(self):
        self.calls = []

    def search(self, query, **options):
        self.calls.append((query, options))
        return [{"id": 0, "name": "Jira", "description": "Read and update Jira issues", "support": 2,
                 "source": {"kind": "mcp_server", "registry": "com.example/jira", "repo": "https://github.com/e/jira"}},
                {"id": 1, "name": "brief-only", "brief": "one line"}]


def test_mcp_servers_are_searched_only_when_their_index_is_served(tmp_path):
    store = Store(tmp_path)
    key = store.add_key("someone", 5)
    with TestClient(build_app(Router(), store), base_url="http://127.0.0.1:8765") as closed:
        assert closed.post("/v1/mcp/search", headers=auth(key), json={"query": "x"}).status_code == 404
        assert "search_mcp_servers" not in json.dumps(closed.post("/mcp", headers={**MCP_HEADERS, **auth(key)}, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/list"}).json())
    servers = Servers()
    with TestClient(build_app(Router(), store, servers=servers), base_url="http://127.0.0.1:8765") as client:
        for body in ({}, {"query": " "}, {"query": "x", "k": 21}, {"query": "x", "query_alt": 3}):
            assert client.post("/v1/mcp/search", headers=auth(key), json=body).status_code == 400
        found = client.post("/v1/mcp/search", headers=auth(key), json={"query": "我的 Jira 票", "query_alt": "my Jira tickets"})
        assert found.json() == [{"kind": "mcp_server", "name": "Jira", "description": "Read and update Jira issues",
                                 "source": {"kind": "mcp_server", "registry": "com.example/jira",
                                            "repo": "https://github.com/e/jira"}, "support": 2}]
        assert servers.calls[0] == ("我的 Jira 票", {"alt": "my Jira tickets", "k": 8, "details": True, "more": 0,
                                                    "include_danger": False})
        called = tool(client, key, "search_mcp_servers", {"query": "Jira", "k": 3})
        assert not called.get("isError") and "com.example/jira" in json.dumps(called)
        assert servers.calls[1] == ("Jira", {"alt": None, "k": 3, "details": True, "more": 0, "include_danger": False})
        assert tool(client, key, "search_mcp_servers", {"query": "Jira", "k": 30})["isError"]
        codes = [client.post("/v1/mcp/search", headers=auth(key), json={"query": "x"}).status_code for _ in range(4)]
        assert codes == [200, 200, 200, 429]   # charged like any call; a refused k was not


def test_reports_of_an_ab_test_are_counted_by_side(tmp_path):
    store, client = reporting(tmp_path)
    with client:
        for side, events in (("offered", ("search", "search", "get")), ("control", ("search",)), (None, ("search",))):
            for event in events:
                body = {"event": event, "version": "0.3.0", "ms": 4, **({"group": side} if side else {})}
                body.update({"results": []} if event == "search" else {"skill": "lease-review", "rank": 1})
                assert client.post("/v1/report", json=body).json() == {"ok": True}
        assert client.post("/v1/report", json={"event": "search", "version": "0.3.0", "ms": 4,
                                               "group": "the user's own words"}).status_code == 400
        stats = client.get("/v1/stats", headers=auth(store.add_key("owner", 10, admin=True))).json()["reports"]
    assert stats["groups"] == {"offered": {"search": 2, "no result": 2, "get": 1},
                               "control": {"search": 1, "no result": 1}}
    assert next(iter(stats["daily"].values()))["search"] == 4      # reports without a side still count
