import numpy as np
import pytest

from shaula.router.description_rank import MODEL, evidence_order, open_vectors, passage, reorder, vector_path


def test_sidecar_rejects_stale_order_and_text(tmp_path):
    rows = [{"name":"shared","description":"draw charts"},{"name":"shared","description":"clean audio"}]
    path = vector_path(tmp_path,map(passage,rows))
    np.save(path,np.zeros((2,768),dtype=np.float16))
    assert open_vectors(tmp_path,rows,MODEL).shape == (2,768)
    with pytest.raises(FileNotFoundError):
        open_vectors(tmp_path,rows[::-1],MODEL)
    rows[0]["description"] = "new description"
    with pytest.raises(FileNotFoundError):
        open_vectors(tmp_path,rows,MODEL)


def test_reordering_preserves_candidate_set_and_unique_explicit_name():
    old = [7,4,2]
    semantic = {7:.82,4:.82,2:.86}
    result = reorder(old,semantic,[.7,.94,.80],[7])
    assert result[0] == 4 and set(result) == set(old)
    assert reorder(old,semantic,[.7,.94,.80],[7],pinned={2})[0] == 2


def test_distinctive_query_term_breaks_a_tie_without_overriding_a_pin():
    rows = [{"name":"shared","description":"render a table"},
            {"name":"shared","description":"render a csv table"}]
    args = ([0,1], {0:.9,1:.9}, [.8,.8], "render csv table", rows)
    assert evidence_order(*args, set()) == [1,0]
    assert evidence_order(*args, {0}) == [0,1]
