"""Skills sent in by their authors: queued, read, decided by a person, then added by the update round."""
import json

import pytest
from test_refresh import GAMMA, build, encode, hub, row  # noqa: F401  (hub is a fixture)

from shaula.router import refresh, submissions
from shaula.router.submissions import Submissions, parse

quiet = lambda *_: None
SKILL = {"path": "skills/notes/SKILL.md", "name": "notes", "description": "Turn notes into decisions.",
         "sha256": "0" * 64, "level": "no_finding", "basis": "rule-scan",
         "scanner": {"name": "cisco-skill-scanner", "max": "INFO", "high": []}}


def test_a_submission_names_a_public_repository_and_at_most_one_folder():
    assert parse({"repo": "owner/name"}) == ("owner/name", "", "")
    assert parse({"repo": "https://github.com/owner/name.git"})[:2] == ("owner/name", "")
    assert parse({"repo": "https://github.com/owner/name/tree/main/skills/x", "note": " mine "}) == (
        "owner/name", "skills/x", "mine")
    assert parse({"repo": "owner/name", "path": "/skills/x/SKILL.md"})[1] == "skills/x"
    for bad in ({"repo": "https://gitlab.com/a/b"}, {"repo": "a"}, {"repo": "owner/name", "path": "../etc"},
                {"repo": "owner/name", "path": "a;rm -rf"}, {}, {"repo": "owner/name", "note": "x" * 1001}):
        with pytest.raises(ValueError):
            parse(bad)


def queue(tmp_path, read=None, **options):
    return Submissions(tmp_path, read=read or (lambda repo, path: ("c" * 40, [SKILL])), start=False, **options)


def test_a_submission_is_read_then_waits_for_a_person_and_only_its_sender_sees_it(tmp_path):
    subs = queue(tmp_path)
    sent = subs.submit("alice", {"repo": "owner/notes", "path": "skills/notes", "note": "please"})
    assert sent["status"] == "queued" and subs.submit("bob", {"repo": "owner/notes", "path": "skills/notes"})["id"] == sent["id"]
    assert subs.work_once() is True and subs.work_once() is False
    mine = subs.one(sent["id"], "alice")
    assert mine["status"] == "waiting" and mine["skills"] == [
        {"path": "skills/notes/SKILL.md", "name": "notes", "level": "no_finding", "why": None}]
    with pytest.raises(submissions.Refused):
        subs.one(sent["id"], "mallory")
    full = subs.listing("waiting")[0]
    assert "sender" not in full and full["skills"][0]["browse"] == "https://github.com/owner/notes/tree/" + "c" * 40 + "/skills/notes"
    assert full["skills"][0]["scanner"]["name"] == "cisco-skill-scanner"


def test_a_key_sends_a_few_skills_a_day(tmp_path):
    subs = queue(tmp_path, per_key_daily=2)
    subs.submit("alice", {"repo": "owner/a"})
    subs.submit("alice", {"repo": "owner/b"})
    with pytest.raises(submissions.Refused, match="2 skills a day"):
        subs.submit("alice", {"repo": "owner/c"})


def test_a_repository_that_cannot_be_read_fails_with_a_reason(tmp_path):
    def broken(repo, path):
        raise ValueError("owner/gone could not be read (gone: not found). Is it public?")

    subs = queue(tmp_path, read=broken)
    sent = subs.submit("alice", {"repo": "owner/gone"})
    subs.work_once()
    got = subs.one(sent["id"], "alice")
    assert got["status"] == "failed" and "Is it public?" in got["problem"]
    empty = queue(tmp_path / "2", read=lambda repo, path: ("c" * 40, []))
    empty.submit("alice", {"repo": "owner/empty"})
    empty.work_once()
    assert empty.listing("failed")[0]["problem"] == "No SKILL.md was found there."


def test_a_person_decides_and_says_why(tmp_path):
    subs = queue(tmp_path)
    one, two = (subs.submit("alice", {"repo": f"owner/{n}"})["id"] for n in ("one", "two"))
    with pytest.raises(submissions.Refused, match="Only a waiting"):
        subs.decide(one, {"decision": "approve", "note": "read it"})
    subs.work_once(), subs.work_once()
    with pytest.raises(ValueError, match="Say in note"):
        subs.decide(one, {"decision": "approve"})
    with pytest.raises(ValueError, match="tier"):
        subs.decide(one, {"decision": "approve", "tier": "danger", "note": "x"})
    assert subs.decide(one, {"decision": "approve", "tier": "caution", "note": "asks for an API key in chat"})["status"] == "approved"
    assert subs.decide(two, {"decision": "reject", "note": "copies another skill"})["status"] == "rejected"
    assert subs.one(two, "alice")["decision_note"] == "copies another skill"
    assert [s["id"] for s in subs.approved()] == [one]


def test_an_approved_skill_is_added_by_the_update_round_with_the_reviewers_tier(hub, tmp_path):
    first, second = hub
    subs = Submissions(tmp_path / "data", start=False)       # reads the stand-in repository for real
    sent = subs.submit("alice", {"repo": "owner/notes", "path": "skills/gamma"})
    subs.work_once()
    waiting = subs.one(sent["id"], "x", admin=True)
    assert waiting["commit"] == second and [s["path"] for s in waiting["skills"]] == [GAMMA]    # only that folder
    subs.decide(sent["id"], {"decision": "approve", "tier": "no_finding", "note": "read SKILL.md, nothing runs"})

    index, work, out = tmp_path / "index", tmp_path / "work", tmp_path / "out"
    build(index, [row("other", "o/SKILL.md", "a" * 40, repo="someone/else")], [])
    meta = json.loads((index / "cli_meta.json").read_text(encoding="utf8"))
    (work).mkdir()
    (work / refresh.RESULTS).write_text(json.dumps({"repo": "someone/else", "state": "same", "commit": "a" * 40}) + "\n")
    approved = submissions.add_approved(subs, work, meta, log=quiet)
    refresh.apply(index, work, out, encode=encode, log=quiet)
    given, added = submissions.after_apply(out, approved, today="2026-12-07")
    new = {m["name"]: m for m in json.loads((out / "cli_meta.json").read_text(encoding="utf8"))}
    assert sorted(new) == ["gamma", "other"] and given == 1 and added == {sent["id"]: "added"}
    assert new["gamma"]["safety"]["tier"] == "no_finding" and new["gamma"]["safety"]["basis"] == "reviewed"
    assert new["gamma"]["safety"]["why"].startswith("Sent by its author, read by a person: read SKILL.md")
    assert subs.one(sent["id"], "alice")["status"] == "approved"        # marked added only once the round switches
    subs.mark_added(sent["id"])
    assert subs.one(sent["id"], "alice")["status"] == "added"


def test_the_server_takes_submissions_and_only_admin_keys_decide(tmp_path):
    pytest.importorskip("mcp")
    from starlette.testclient import TestClient
    from test_online import Router, auth

    from shaula.router.online import Store, build_app

    store = Store(tmp_path)
    author, admin = store.add_key("author", 50), store.add_key("owner", 50, admin=True)
    subs = queue(tmp_path)
    with TestClient(build_app(Router(), store), base_url="http://127.0.0.1:8765") as closed:
        assert closed.post("/v1/submissions", headers=auth(author), json={"repo": "a/b"}).status_code != 200
    with TestClient(build_app(Router(), store, submissions=subs), base_url="http://127.0.0.1:8765") as client:
        assert client.post("/v1/submissions", headers=auth(author), json={"repo": "nope"}).status_code == 400
        sent = client.post("/v1/submissions", headers=auth(author), json={"repo": "owner/notes"}).json()
        subs.work_once()
        assert client.get("/v1/submissions", headers=auth(author)).json()[0]["status"] == "waiting"
        assert client.get("/v1/admin/submissions", headers=auth(author)).status_code == 403
        assert [s["id"] for s in client.get("/v1/admin/submissions", headers=auth(admin)).json()] == [sent["id"]]
        decided = client.post(f"/v1/admin/submissions/{sent['id']}", headers=auth(admin),
                              json={"decision": "approve", "tier": "no_finding", "note": "read it"})
        assert decided.status_code == 200 and decided.json()["status"] == "approved"
        assert client.post(f"/v1/admin/submissions/{sent['id']}", headers=auth(admin),
                           json={"decision": "reject", "note": "x"}).status_code == 409
