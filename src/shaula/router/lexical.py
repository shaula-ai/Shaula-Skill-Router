"""Read-only skill discovery over the catalog row order; no skill code is loaded."""
import re
import sqlite3
import threading
from pathlib import Path

_WORDS = re.compile(r"[a-z][a-z0-9]*|[0-9]+|[\u3400-\u9fff]+")
_STOP = set("a an the it in at on that of for as i it is my to can we our with and or from into how".split())
_HAN = re.compile("[\u3400-\u9fff]")
# Words of a request that say nothing about the task (KeywordIndex). The Chinese ones are pairs
# of characters, as terms() yields them.
_NO_TASK = frozenset("""
    be is are was were been do does did done have has had having i'm im me you your yours he she
    they them their this these those there here what which who when where why how not no so but if
    then than too very just also some any all every each more most much many still keep keeps get
    gets getting got want wants wanted need needs needed like make sure please help would could
    should will am its s t re ve ll d m don doesn isn using use used while about up out over by as
    only one ones thing things something anything without instead ideally actually really way see
    know tell let us
    我的 我想 想要 幫我 我們 我有 可以 怎麼 怎樣 什麼 甚麼 這個 那個 這些 那些 一個 一些 一直 每次 但是 可是 而且 因為 所以 如果 還是 還有 有沒 沒有 不是 不會 不要
    不能 不知 知道 需要 希望 最好 現在 已經 要怎 麼做 麼辦 該怎 直接 自己 不到 出來 起來 時候 之後 的時 都是 就是 或是 以及 並且 這樣 很多 讓我 能不 不用
""".split())
_MAX_TERMS = 80
_RANK_OFFSET = 12
_AGREEMENT = 0.5    # measured on the starter's 929 searches; see fuse_channels
_OTHER_LANGUAGE_FILL = 1.0    # the router gives it to the keyword channel only (measured); see fuse_channels
FILE_NAME = "lexical.sqlite"


def terms(text):
    for word in _WORDS.findall(text.casefold()):
        if word.isascii() or len(word) == 1:
            yield word
        else:
            yield from (word[i:i+2] for i in range(len(word)-1))


def _rows(metadata):
    # Trigger phrases are searchable text too: for most skills they are the only Chinese wording.
    for i, m in enumerate(metadata):
        yield (i+1, " ".join(terms(m["name"])), " ".join(terms(m.get("description") or "")),
               " ".join(terms("\n".join(m.get("triggers") or ()))))


class LexicalIndex:
    """BM25 over name, description and trigger phrases.

    Pass metadata to build in memory, or path to open an index written by save().
    """

    def __init__(self, metadata=None, *, path=None):
        # A saved index is opened once per thread: one connection runs one query at a time, and
        # a search sends its phrasings together. An index in memory has only its one connection.
        self._uri, self._own = None, threading.local()
        if path is not None:
            self._uri = f"{Path(path).resolve().as_uri()}?mode=ro"
            self._db    # opens it now, so a missing or broken file fails here
            return
        self._memory = sqlite3.connect(":memory:", check_same_thread=False)
        try:
            self._fill(self._memory, metadata)
            self._memory.execute("PRAGMA query_only=ON")
        except sqlite3.Error as exc:
            self._memory.close()
            raise RuntimeError("Could not build the skill search index; SQLite FTS5 is required.") from exc

    @property
    def _db(self):
        if self._uri is None:
            return self._memory
        if getattr(self._own, "db", None) is None:
            self._own.db = sqlite3.connect(self._uri, uri=True, check_same_thread=False)
        return self._own.db

    @staticmethod
    def _fill(db, metadata):
        db.execute("CREATE VIRTUAL TABLE skills USING fts5(name,description,triggers,content='')")
        with db:
            db.executemany("INSERT INTO skills(rowid,name,description,triggers) VALUES(?,?,?,?)",
                           _rows(metadata))

    @classmethod
    def save(cls, metadata, path):
        """Write the index to disk so a large catalog opens without re-tokenising every row."""
        path = Path(path)
        path.unlink(missing_ok=True)
        db = sqlite3.connect(path)
        try:
            cls._fill(db, metadata)
        finally:
            db.close()

    def search(self, query, depth):
        words = list(dict.fromkeys(t for t in terms(query) if t not in _STOP))[:_MAX_TERMS]
        if not words:
            return []
        expression = " OR ".join(f'"{w}"' for w in words)
        return [i-1 for (i,) in self._db.execute(
            "SELECT rowid FROM skills WHERE skills MATCH ? ORDER BY bm25(skills),rowid LIMIT ?",
            (expression, depth),
        )]


class KeywordIndex(LexicalIndex):
    """The installed skills matched by words alone, for an install without the model.

    Unlike LexicalIndex, whose ranking is one vote among several, this one is the whole answer:
    English words are matched by their stem, words that carry no task are dropped, a word in the
    name counts double, and the wordings of a request are joined by adding up their scores, not
    their ranks. By rank, the Chinese wording of a request had as much say as the English one even
    when it shared next to nothing with skills described in English. With 200 skills installed, a
    request naming its task in both languages found its skill first 73% of the time that way and
    95% this way; in Chinese alone, 57% and 78% (skills not used for tuning).
    """

    _NAME, _OTHER = 2.0, 1.0

    @staticmethod
    def _fill(db, metadata):
        db.execute("CREATE VIRTUAL TABLE skills USING fts5(name,description,triggers,tokenize='porter unicode61')")
        with db:
            db.executemany("INSERT INTO skills(rowid,name,description,triggers) VALUES(?,?,?,?)",
                           _rows(metadata))

    def _scores(self, text, depth):
        words = list(dict.fromkeys(t for t in terms(text) if t not in _STOP and t not in _NO_TASK))[:_MAX_TERMS]
        if not words:
            return []
        return self._db.execute(
            "SELECT rowid-1,-bm25(skills,?,?,?) AS score FROM skills WHERE skills MATCH ? ORDER BY score DESC,rowid LIMIT ?",
            (self._NAME, self._OTHER, self._OTHER, " OR ".join(f'"{w}"' for w in words), depth)).fetchall()

    def rank(self, texts, depth=50):
        """Rows that share words with any of the wordings, best first."""
        total = self.scores(texts, depth)
        return sorted(total, key=lambda row: (-total[row], row))

    def scores(self, texts, depth=50):
        """{row: score} for the rows that share words with any of the wordings."""
        texts = [text for text in dict.fromkeys(texts) if text and text.strip()]
        chinese = [text for text in texts if _HAN.search(text)]
        english = [text for text in texts if not _HAN.search(text)]
        if chinese and not english:
            # Only then: next to a real English wording the word list made results worse.
            from .zh_terms import english as known_words
            english = [words for words in map(known_words, chinese) if words]
        total = {}
        for wordings in (chinese, english):
            for text in wordings:
                for row, score in self._scores(text, depth):
                    total[row] = total.get(row, 0.0) + score / len(wordings)
        return total


def fuse_channels(channels, weights=None, pinned=(), agreement=_AGREEMENT, languages=None, own_language=None,
                  fill=None):
    """Reciprocal-rank fusion. Each channel is one vote; the rankings inside a channel are
    alternative views of it (another phrasing, a rewrite). A result's vote in a channel is its
    best view's, mixed with its average over the views: `agreement` is the share of the average.
    At 0 only the best view counts, and a result one wording happens to rank first beats one
    that every wording ranks second.

    languages holds, per channel, the language ("zh" or "en") of each of its views, or None to
    leave that channel as it is; own_language(idx) gives the one language a result can be matched
    in at all (a skill with no written phrases, described in English only), or None. A view in the
    other language misses such a result by nature, not by judgement, and averaging that miss in as
    nothing sank skills without phrases whenever a request came in both languages. In the
    average, such a view counts `fill` times the result's best vote among the views in its own
    language instead."""
    fill = _OTHER_LANGUAGE_FILL if fill is None else fill
    total = {}
    for n, views in enumerate(channels):
        weight = weights[n] if weights else 1.0
        langs = languages[n] if languages and languages[n] is not None and len(languages[n]) == len(views) \
            else [None] * len(views)
        kept = [(ranking, lang) for ranking, lang in zip(views, langs) if ranking]
        best, summed, own_best, seen_in = {}, {}, {}, {}
        for place, (ranking, lang) in enumerate(kept):
            for rank, idx in enumerate(ranking, 1):
                vote = weight / (_RANK_OFFSET + rank)
                summed[idx] = summed.get(idx, 0) + vote
                if vote > best.get(idx, 0):
                    best[idx] = vote
                if own_language is not None and lang:
                    seen_in.setdefault(idx, set()).add(place)
                    if vote > own_best.get((idx, lang), 0):
                        own_best[idx, lang] = vote
        for idx, vote in best.items():
            if own_language is not None and fill:
                lang = own_language(idx)
                mine = own_best.get((idx, lang), 0) if lang else 0
                if mine:
                    missed = sum(1 for place, (_, other) in enumerate(kept)
                                 if other and other != lang and place not in seen_in[idx])
                    summed[idx] += fill * mine * missed
            total[idx] = total.get(idx, 0) + (1 - agreement) * vote + agreement * summed[idx] / len(kept)
    return sorted(total, key=lambda idx: (idx in pinned, total[idx]), reverse=True)


def fuse(dense, lexical, expansion=(), pinned=()):
    # The rewrite is another view of the lexical channel, not a third vote.
    return fuse_channels([[dense], [lexical, expansion]], pinned=pinned)
