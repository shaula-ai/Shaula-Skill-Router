"""
shaula-skill-router — Production-grade tool routing for AI agents.

Quick usage::

    # Route an intent to a CLI
    from shaula import router
    result = router.route("查上週銷售總額")

    # Validate a manifest you wrote
    from shaula.router import validator
    r = validator.validate_file("my-tool.json")
    if not r.ok:
        for e in r.errors: print("ERROR:", e)

    # The skills installed on this machine that fit a request (no model needed)
    from shaula.router import find_skills
    for skill in find_skills("檢查租約", "review a lease"):
        print(skill["name"], skill["source"]["path"])

The package makes no external API calls. Path B of the router returns
empty params; the caller decides how to fill them.
"""

import os
import threading

from shaula.router import validator

__version__ = "0.3.4"


def __getattr__(name):
    # SkillRouter needs numpy, faiss and the model (the "local" extra). The MCP server and the
    # online catalog's client work without them, so the import waits until someone asks.
    if name == "SkillRouter":
        from shaula.router.router import SkillRouter
        return SkillRouter
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class _DefaultRouter:
    """Lazy-initialized default router. Forwards every attribute to a real
    ``SkillRouter`` instance built on first access."""

    __slots__ = ("_impl",)

    def __init__(self) -> None:
        self._impl = None

    def _get(self):
        if self._impl is None:
            from shaula.router.router import SkillRouter
            self._impl = SkillRouter()
        return self._impl

    def __getattr__(self, name):
        return getattr(self._get(), name)

    def __repr__(self) -> str:
        state = "loaded" if self._impl is not None else "not loaded yet"
        return f"<shaula.router.router default SkillRouter ({state})>"


_default_router = _DefaultRouter()


def route(query: str):
    """Route an intent using the lazily initialized default router."""
    return _default_router.route(query)


_installed, _installing = None, threading.Lock()


def find_skills(request: str, *wordings: str, k: int = 5) -> list[dict]:
    """The skills installed on this machine that fit a request, best first, each with its name,
    full description and the path of its SKILL.md: for a program that runs a model of its own.

    request and wordings say the same task in different words. Give it in Chinese and in English
    (most skills are described in English), and add the person's own words when a model rewrote
    them. Without a search model the list is empty when no skill shares a word with the request;
    with one it holds the nearest skills, whether or not one fits. Skills added with shaula-add count when their SKILL.md is on this machine; an
    index does not. The skills are read once, at the first call. Nothing is sent anywhere.
    """
    global _installed
    with _installing:                # several threads may ask first; the model is loaded once
        if _installed is None:
            from shaula.router import installed, local_first, user_skills
            skills = [skill for skill in user_skills.together(user_skills.load(), installed.find())
                      if os.path.isfile(user_skills.here(skill) or "")]
            if not skills:
                raise RuntimeError("No skills were found on this machine.")
            nowhere = __file__       # a file holds no index and no added skills: only `skills` are searched
            _installed = local_first.local_layer(nowhere, nowhere, skills)
    texts = [text for text in (request, *wordings) if text and text.strip()]
    if not texts or k < 1:
        return []
    found = _installed.search(texts[0], alt=texts[1] if len(texts) > 1 else None, also=tuple(texts[2:]), k=min(k, 200),
                              details=True)     # details: rows carry their id
    return [_installed.describe(row["id"]) for row in found]


__all__ = ["SkillRouter", "find_skills", "route", "validator"]
