from shaula.router.lexical import LexicalIndex, fuse


def test_source_rows_are_not_collapsed_by_name():
    index = LexicalIndex([{"name":"shared","description":"convert drawings into PDF"},
                          {"name":"shared","description":"extract subtitles from interviews"}])
    assert index.search("subtitles", 3) == [1]


def test_queries_are_literal_and_match_chinese_substrings():
    index = LexicalIndex([{"name":"notes","description":"會議逐字稿整理"}])
    assert index.search('逐字稿 OR ")))', 3) == [0]
    assert index.search('!!!', 3) == []


def test_rewrite_is_not_a_second_vote_for_the_same_channel():
    assert fuse([1, 2], [2, 3], [2, 3]) == fuse([1, 2], [2, 3])
    assert fuse([1], [3], [4], {1})[0] == 1
