import os
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def no_real_user_skills(tmp_path_factory, monkeypatch):
    """Tests must not pick up skills the developer added with shaula-add."""
    from shaula.router import user_skills

    monkeypatch.setattr(user_skills, "DEFAULT_DIR", tmp_path_factory.mktemp("user-skills"))
    monkeypatch.setenv("SHAULA_TELEMETRY", "0")   # tests never send usage reports
    source = str(Path(user_skills.__file__).resolve().parents[2])   # processes a test starts import the same code
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(filter(None, [source, os.environ.get("PYTHONPATH")])))
    monkeypatch.setenv("SHAULA_CACHE_DIR", str(tmp_path_factory.mktemp("cache")))   # nor write vectors under ~
