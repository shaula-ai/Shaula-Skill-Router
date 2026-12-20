"""The unattended round: the new index is used only when it was built and passed its test."""
import json

from test_refresh import build, row

from shaula.router import autoupdate

quiet = lambda *_: None
FIRST = "a" * 40


def make_root(tmp_path, n=50):
    root = tmp_path / "root"
    (root / "indexes").mkdir(parents=True)
    (root / "work").mkdir()
    current = root / "current"          # a real folder stands in for the link where links need privileges
    build(current, [row(f"skill{i}", f"s{i}/SKILL.md", FIRST) for i in range(n)], [])
    return root


def fake_apply(skills):
    def apply(index, work, out, allow_drop, log):
        build(out, [row(f"skill{i}", f"s{i}/SKILL.md", FIRST) for i in range(skills)], [])
        return {"skills_before": 50, "skills_after": skills, "second_scanner_alarms": 2}
    return apply


class Router:
    """Answers every search with its first row, or with the rows it is told to show."""
    show = (0,)

    def __init__(self, index_dir, user_dir):
        self.rows = len(json.loads((index_dir / "cli_meta.json").read_text(encoding="utf8")))

    def search(self, query, k, details):
        return [{"id": row} for row in self.show if row < self.rows]


def run(root, skills, test=None, check=None):
    switched = []
    line = autoupdate.round_(root, log=quiet, check=check or (lambda *a, **k: {"same": 3, "moved": 1}),
                             apply=fake_apply(skills), switch=lambda root, out: switched.append(out.name),
                             test=test or (lambda out, before, drop: autoupdate.smoke_test(out, before, drop, Router)),
                             now=lambda: 1765152000)
    return line, switched


def test_a_good_round_switches_tells_the_server_and_keeps_a_record(tmp_path):
    root = make_root(tmp_path)
    line, switched = run(root, 50)
    assert line["outcome"] == "switched" and switched == ["current@20251208-0000"]
    assert line["check"] == {"same": 3, "moved": 1} and line["report"]["second_scanner_alarms"] == 2
    assert (root / "reload").read_text().strip() == "20251208-0000"
    assert json.loads((root / "rounds.jsonl").read_text(encoding="utf8"))["outcome"] == "switched"


def test_an_index_that_lost_too_many_skills_is_not_used_and_is_removed(tmp_path):
    root = make_root(tmp_path)
    line, switched = run(root, 40)
    assert line["outcome"] == "rejected" and switched == [] and not (root / "reload").exists()
    assert "40 skills, down from 50" in line["problems"][0]
    assert list((root / "indexes").iterdir()) == []


def test_an_index_that_shows_a_danger_skill_is_not_used(tmp_path):
    root = make_root(tmp_path)

    def apply(index, work, out, allow_drop, log):
        meta = [row(f"skill{i}", f"s{i}/SKILL.md", FIRST) for i in range(50)]
        meta[0]["safety"] = {"tier": "danger", "basis": "rule-scan", "commit": FIRST}
        build(out, meta, [])
        return {}

    switched = []
    line = autoupdate.round_(root, log=quiet, check=lambda *a, **k: {}, apply=apply,
                             test=lambda out, before, drop: autoupdate.smoke_test(out, before, drop, Router),
                             switch=lambda root, out: switched.append(out))
    assert line["outcome"] == "rejected" and switched == []
    assert any("marked danger was shown" in p for p in line["problems"])


def test_a_failing_check_leaves_the_server_alone(tmp_path):
    root = make_root(tmp_path)

    def refused(*args, **kwargs):
        raise ValueError("GitHub keeps refusing")

    line, switched = run(root, 50, check=refused)
    assert line["outcome"] == "failed" and "GitHub keeps refusing" in line["problems"][0] and switched == []


def test_old_index_folders_are_deleted_but_not_the_one_in_use(tmp_path):
    root = make_root(tmp_path)
    for name in ("old1", "old2", "old3"):
        (root / "indexes" / name).mkdir()
    line, _ = run(root, 50)
    assert line["outcome"] == "switched"
    left = sorted(p.name for p in (root / "indexes").iterdir())
    assert len(left) == 3 and "current@20251208-0000" in left


def test_the_real_router_passes_the_smoke_test_on_a_real_index(tmp_path):
    root = make_root(tmp_path)
    assert autoupdate.smoke_test(root / "current") == []


class Sent:
    """Stands in for submissions.Submissions: one approved skill, listed in the index the round builds."""

    def __init__(self):
        self.added = []

    def approved(self):
        return [{"id": 7, "repo": "owner/notes", "commit": FIRST, "tier": "no_finding", "decision_note": "read it",
                 "skills": [{"path": "s0/SKILL.md"}]}]

    def mark_added(self, number, how="added"):
        self.added.append((number, how))


def test_an_approved_submission_gets_its_tier_and_is_marked_added_only_after_the_switch(tmp_path):
    for skills, outcome, added in ((40, "rejected", []), (50, "switched", [(7, "added")])):
        root, sent = make_root(tmp_path / outcome), Sent()
        built = []

        def apply(index, work, out, allow_drop, log):
            built.append(out)
            return fake_apply(skills)(index, work, out, allow_drop, log)

        line = autoupdate.round_(root, log=quiet, check=lambda *a, **k: {}, apply=apply, submissions=sent,
                                 test=lambda out, before, drop: autoupdate.smoke_test(out, before, drop, Router),
                                 switch=lambda root, out: None)
        assert line["outcome"] == outcome and sent.added == added
        if outcome == "switched":
            meta = json.loads((built[0] / "cli_meta.json").read_text(encoding="utf8"))
            assert meta[0]["safety"]["basis"] == "reviewed" and meta[0]["safety"]["tier"] == "no_finding"
            assert line["submissions"] == {"skills_given_review": 1, "submissions_added": 1}
