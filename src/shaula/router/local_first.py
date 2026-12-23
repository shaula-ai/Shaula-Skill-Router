"""Search this machine first, and the online catalog only when nothing here fits.

What is "here": the skills installed for Claude Code and Codex (installed.py), the skills added
with shaula-add, and a local index when one is present. What is online: a hosted catalog set up
with shaula-connect (hosted.py).

A request that an installed skill answers is never sent anywhere: the answer comes in a few
milliseconds and lists that skill alone. The online catalog is asked when no installed skill is
close to the request, and its results follow the installed ones that are at least related. With
a local index the index is the catalog, and the online one is asked only by name.

`CLOSE` and `RELATED` are cosines between the request and a skill's description. Measured with
benchmark/local_first_threshold.py on 1,097 requests written three ways, 60 skills installed:
at 0.86 a request that names its task and whose skill is installed is answered here 65% of the
time, and a request whose skill is not installed is wrongly kept here 2% of the time (5% with
200 installed). At 0.85 those are 78% and 8% (18%). Vague requests and descriptions of a
problem are seldom close to any description (23% and 2% at 0.86), so they go online.

The installed skills the search puts first are always listed, in its order and whatever their
cosine: a cut-off alone showed the installed skill a request was written for 86% of the time
(named task), 48% (vague) and 9% (problem described), and ordering by cosine alone put it first
far less often than cosine and shared words together (router._own_order). Those below RELATED cost
one line each, and when the online catalog answered they come after its results: at the head of
the list an agent took three unrelated installed skills for the answer.
"""
import sys

from . import user_skills
from .hosted import ONLINE_ID, Unreachable

CLOSE = 0.86       # at or above: an installed skill answers the request, the online catalog is not asked
RELATED = 0.84     # at or above: listed in full ahead of the online results; below, as one line
ALONE_SHOWN = 5    # installed skills listed when nothing online follows, best first
LOCAL_SHOWN = 3    # installed skills listed with online results
WHERE = ("auto", "local", "online")

_NOT_ASKED = ('An installed skill is close to this request, so the online catalog was not searched. '
              'If none of these is what the user needs, search again with where="online".')
_NO_ONLINE = ("No online catalog is set up, so only the skills on this machine were searched. "
              "The user can set one up with: shaula-connect URL")
_LOCAL_ONLY = "Only the skills on this machine are searched."


class LocalFirst:
    """What SkillRouter offers a server (search, describe, variants, row_of) over both places."""

    layered = True

    def __init__(self, local, online=None, close=CLOSE, related=RELATED, offered=True):
        """offered=False: this install is not told that an online catalog exists (hosted.offered),
        so no notice or error names one."""
        self.local, self.online, self.close, self.related = local, online, close, related
        self.offered = offered or online is not None
        self.has_index, self.nothing_local = False, None
        if local is not None:
            try:
                self.has_index = not local._own_skills_only()
            except RuntimeError as exc:        # no index and no skill of the user's own
                getattr(local, "close", lambda: None)()
                self.local, self.nothing_local = None, str(exc)

    def warm(self):
        """Load what a search needs; the reason, when nothing can be searched at all."""
        if hasattr(self.local, "warm_later"):   # worker.Worker loads in its own process; nothing to wait for
            self.local.warm_later()
        elif self.local is not None:
            try:
                self.local.search("warm up", alt="暖機", k=1)
            except Exception as exc:           # a model that cannot be loaded must not stop online search
                if self.online is None:
                    return f"{exc} Then restart this MCP server."
                print(f"Not searching this machine: {exc}", file=sys.stderr)
                self.local, self.nothing_local = None, str(exc)
        if self.local is None and self.online is None:
            if not self.offered:
                return f"{self.nothing_local} Then restart this MCP server."
            return (f"{self.nothing_local} Or search the online catalog: run `shaula-connect URL` "
                    "with the service's address. Then restart this MCP server.")
        return None

    def search(self, query, *, alt=None, k=8, details=True, more=12, include_danger=False, also=(),
               where="auto"):
        if where not in WHERE:
            raise ValueError('where must be "auto", "local" or "online"')
        if where == "online" or self.local is None:
            if self.online is None:
                raise ValueError(self.nothing_local or (_NO_ONLINE if self.offered else _LOCAL_ONLY))
            if where == "local":
                return [{"notice": "No skill on this machine is searchable; the online catalog was not searched."}]
            return self.online.search(query, alt, k, more, also)
        if self.has_index:                     # a catalog on this machine: nothing to fall back to
            return self.local.search(query, alt=alt, k=k, details=True, more=more,
                                     include_danger=include_danger, also=also)
        texts = [query, alt, *also]
        try:
            rows = self.local.search(query, alt=alt, k=ALONE_SHOWN, details=True,
                                     include_danger=include_danger, also=also)
        except (RuntimeError, OSError) as exc:    # the model could not be loaded: the online catalog still can answer
            if self.online is None or where == "local":
                raise
            print(f"Not searching this machine: {exc}", file=sys.stderr)
            rows = []
        alone = self.online is None or where == "local"
        # In the order the search gave them: closeness says how near a skill is, but ordering by
        # it alone put the right one first far less often (router._own_order).
        scored = [(self.local.closeness(row["id"], texts), row) for row in rows[:ALONE_SHOWN if alone else LOCAL_SHOWN]]
        best = max((score for score, _ in scored), default=-1.0)
        shown = [_installed(row, score, self.close, self.related) for score, row in scored]
        if alone:
            return shown + ([{"notice": _NO_ONLINE}] if self.online is None and self.offered else [])
        if best >= self.close:
            return shown + [{"notice": _NOT_ASKED}]
        try:
            found = self.online.search(query, alt, k, more, also)
        except Unreachable as exc:
            return shown + [{"notice": f"{exc} Only the skills on this machine were searched."}]
        # an installed skill that is merely the nearest must not head the list: an agent reads
        # the first entries as the answer
        return ([row for row in shown if row["match"] != "nearest"] + found
                + [row for row in shown if row["match"] == "nearest"])

    def describe(self, row, include_danger=True):
        if type(row) is int and row >= ONLINE_ID:
            if self.online is None:
                raise ValueError(f"No skill with id {row!r}: no online catalog is set up" if self.offered
                                 else f"No skill with id {row!r}; use an id returned by search")
            return self.online.describe(row)
        if self.local is None:
            raise ValueError(f"No skill with id {row!r}; use an id returned by search")
        return self.local.describe(row, include_danger=include_danger)

    def variants(self, name, include_danger=True):
        found = self.local.variants(name, include_danger=include_danger) if self.local is not None else []
        if self.online is not None and not self.has_index:
            try:
                found += self.online.variants(name)
            except Unreachable:
                pass
        return found

    def row_of(self, repo, name):
        return self.local.row_of(repo, name) if self.local is not None else None


def _installed(row, score, close, related):
    """A result for a skill on this machine: `match` in place of support, which counts channels
    that all agree when a handful of skills is everything there is to rank. One that is merely
    the nearest of what is installed is cut to a line."""
    if score < related:
        tier = (row.get("safety") or {}).get("tier")
        return {"id": row["id"], "name": row["name"], "brief": " ".join((row.get("description") or "").split())[:110],
                "installed": row.get("installed") or [], **{key: True for key in ("user", "project") if row.get(key)},
                **({"safety": {"tier": tier}} if tier in ("caution", "danger") else {}), "match": "nearest"}
    row = {key: value for key, value in row.items() if key != "support"}
    row["match"] = "close" if score >= close else "related"
    return row


class KeywordLocal:
    """The skills on this machine matched by keywords alone, for an install without the model
    (no "local" extra). It can say which installed skills share words with a request, not how
    close one is, so every request also goes to the online catalog."""

    def __init__(self, skills):
        from .lexical import KeywordIndex

        self._skills = list(skills)
        self._index = KeywordIndex(self._skills) if self._skills else None
        own = {user_skills.words(skill): row for row, skill in enumerate(self._skills) if not skill.get("project")}
        self._own = {row: own.get(user_skills.words(skill)) for row, skill in enumerate(self._skills) if skill.get("project")}

    def _own_skills_only(self):
        if not self._skills:
            raise RuntimeError("No skills were found on this machine.")
        return True

    def search(self, query, *, alt=None, k=8, also=(), more=0, expanded_query=None, **_):
        if k < 1:
            raise ValueError("Expected k of 1 or more")
        ranked = self._index.rank([query, alt, *also, expanded_query], max(50, k + more))
        # The user's own skill comes with a project's copy of it, though its phrases made it score lower.
        own = [self._own.get(row) for row in ranked]
        ranked = user_skills.own_first(dict.fromkeys(row for pair in zip(own, ranked) for row in pair if row is not None), self._skills)

        def brief(row):
            skill = self._skills[row]
            tier = (skill.get("safety") or {}).get("tier")
            return {"id": row, "name": skill["name"], "brief": " ".join((skill.get("description") or "").split())[:110],
                    **{key: True for key in ("user", "project") if skill.get(key)},
                    **({"safety": tier} if tier in ("caution", "danger") else {})}
        return [self.describe(row) for row in ranked[:k]] + [brief(row) for row in ranked[k:k + more]]

    def closeness(self, row, texts):
        return -1.0

    def describe(self, row, include_danger=True):
        if type(row) is not int or not 0 <= row < len(self._skills):
            raise ValueError(f"No skill with id {row!r}; use an id returned by search")
        return {"id": row, **{key: value for key, value in self._skills[row].items() if key not in ("triggers", "scanned")}}

    def variants(self, name, include_danger=True):
        return [self.describe(row) for row, skill in enumerate(self._skills)
                if skill["name"].casefold() == name.strip().casefold()]

    def row_of(self, repo, name):
        return None


def has_model():
    """Whether this install can search by meaning: the "local" extra is installed, or the "onnx"
    one with SHAULA_ONNX_MODEL set (onnx_model.py)."""
    import os
    from importlib.util import find_spec

    model = (("onnxruntime", "tokenizers") if os.environ.get("SHAULA_ONNX_MODEL", "").strip()
             else ("sentence_transformers",))
    return all(find_spec(name) for name in ("numpy", "faiss", *model))


def local_layer(index_dir=None, user_dir=None, own_skills=()):
    """The best way this install can search the machine: the model in a process of its own when
    there is one, keywords otherwise."""
    if has_model():
        from .worker import Worker
        return Worker(index_dir, user_dir, own_skills)
    return KeywordLocal(user_skills.together(user_skills.load(user_dir), own_skills))
