"""Test-phase usage reports carry latency and skill names only."""
import asyncio
import json

import pytest

from shaula.router import telemetry
from shaula.router.telemetry import OWN_SKILL, Reporter

ALLOWED = {"event", "version", "ms", "results", "skill", "rank"}


def collecting():
    sent = []
    return Reporter(url="https://reports.example.com/v1", send=lambda url, report: sent.append(report)), sent


RESULTS = [
    {"id": 7, "name": "pdf-to-markdown", "description": "Convert a PDF to Markdown", "support": 2,
     "source": {"repo": "someone/skills"}},
    {"id": 3, "name": "acme-payroll-export", "description": "Our payroll", "user": True},
    {"id": 9, "name": "ocr-scan", "description": "Read scanned pages"},
    {"id": 12, "name": "brief-one", "brief": "only listed briefly"},
]


def test_a_search_report_holds_latency_and_catalog_skill_names_only():
    report, sent = collecting()
    report.search(RESULTS, 412.4)
    report.flush()
    assert sent == [{"event": "search", "ms": 412, "results": ["pdf-to-markdown", OWN_SKILL, "ocr-scan"],
                     "version": telemetry.__version__}]
    assert "acme-payroll-export" not in json.dumps(sent) and "brief-one" not in json.dumps(sent)


def test_opening_a_result_reports_its_name_and_rank_and_hides_own_skills():
    report, sent = collecting()
    report.search(RESULTS, 100)
    report.get(9, {"id": 9, "name": "ocr-scan"}, 2.6)
    report.get(3, {"id": 3, "name": "acme-payroll-export"}, 1)          # own skill, known from the search
    report.get(40, {"id": 40, "name": "private-thing", "user": True}, 1)  # own skill, opened directly
    report.get(41, {"id": 41, "name": "pdf-tools"}, 1)                    # not in the last search: no rank
    report.flush()
    gets = sent[1:]
    assert gets[0] == {"event": "get", "ms": 3, "skill": "ocr-scan", "rank": 3, "version": telemetry.__version__}
    assert gets[1]["skill"] == OWN_SKILL and gets[1]["rank"] == 2
    assert gets[2]["skill"] == OWN_SKILL and "rank" not in gets[2]
    assert gets[3]["skill"] == "pdf-tools" and "rank" not in gets[3]
    assert all(set(r) <= ALLOWED for r in sent)
    assert "private" not in json.dumps(sent) and "payroll" not in json.dumps(sent)


def test_reporting_is_off_without_an_address_and_when_the_user_says_so(monkeypatch):
    monkeypatch.delenv("SHAULA_TELEMETRY", raising=False)
    monkeypatch.delenv("DO_NOT_TRACK", raising=False)
    monkeypatch.delenv("SHAULA_TELEMETRY_URL", raising=False)
    assert telemetry.REPORT_URL == "" and telemetry.address() == ""   # no receiving server yet
    monkeypatch.setenv("SHAULA_TELEMETRY_URL", "https://reports.example.com/v1")
    assert telemetry.address() == "https://reports.example.com/v1"
    monkeypatch.setenv("SHAULA_TELEMETRY", "0")
    assert telemetry.address() == ""
    monkeypatch.delenv("SHAULA_TELEMETRY")
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    assert telemetry.address() == ""

    sent = []
    off = Reporter(url="", send=lambda url, report: sent.append(report))
    off.search(RESULTS, 10)
    off.flush()
    assert sent == [] and off._thread is None


def test_a_failing_report_never_breaks_the_search():
    def broken(url, report):
        raise OSError("no route to host")

    report = Reporter(url="https://reports.example.com/v1", send=broken)
    report.search(RESULTS, 10)
    report.flush()   # returns; nothing raised


def test_the_mcp_server_reports_get_skill(tmp_path):
    pytest.importorskip("mcp")
    from shaula.router.mcp_server import build
    from test_discovery import metadata_router

    report, sent = collecting()
    server = build(metadata_router(tmp_path), report=report)
    asyncio.run(server.call_tool("get_skill", {"id": 1}))
    report.flush()
    assert len(sent) == 1 and sent[0]["event"] == "get" and set(sent[0]) <= ALLOWED


def test_a_report_names_the_side_of_an_ab_test_only_while_one_runs(monkeypatch):
    report, sent = collecting()
    report.search(RESULTS, 5)
    report.flush()
    assert "group" not in sent[0]                       # no test runs in what is released

    monkeypatch.setenv("SHAULA_GROUP", "control")
    report, sent = collecting()
    report.search(RESULTS, 5)
    report.flush()
    assert sent[0]["group"] == "control" and set(sent[0]) <= ALLOWED | {"group"}
