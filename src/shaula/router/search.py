"""Interactive or one-shot read-only skill search: the skills installed on this machine, the ones
added with shaula-add, and the index when there is one. Without a search model it matches keywords."""
import argparse
import os
import re
import sys
import time
from importlib.util import find_spec
from pathlib import Path

from . import installed, safety, telemetry, user_skills
from .cwd_guard import elsewhere
from .local_first import KeywordLocal, has_model
from .query_rewrite import rewrite


def add_options(parser):
    parser.add_argument("query", nargs="?", help="omit to keep the index warm in interactive mode")
    parser.add_argument("--alt", help="the same request in the other language (Chinese <-> English)")
    parser.add_argument("--also", action="append", default=[], metavar="TEXT",
                        help="another wording of the same request, such as the person's own message; repeatable")
    parser.add_argument("--method", choices=("hybrid", "dense", "lexical", "reranked", "evidence"), default="hybrid")
    parser.add_argument("--expand-zh", action="store_true", help="use the local Ollama model for Chinese terms")
    parser.add_argument("-k", type=int, default=3)
    parser.add_argument("--more", type=int, default=0, metavar="N",
                        help="list the next N results briefly (id, name, one line)")
    parser.add_argument("--include-danger", action="store_true",
                        help="also list skills reviewed as dangerous (never ones found malicious)")


def run(router, args, report=None):
    def show(query, alt=None, also=()):
        expanded = None
        if args.expand_zh and args.method != "dense" and re.search(r"[\u3400-\u9fff]", query):
            try:
                expanded = rewrite(query)
            except (OSError, ValueError, KeyError) as exc:
                print(f"Local rewrite unavailable ({type(exc).__name__}); using original.", file=sys.stderr)
        started = time.perf_counter()
        results = router.search(query, k=args.k, method=args.method, expanded_query=expanded,
                                alt=alt, details=True, more=args.more, include_danger=args.include_danger,
                                also=also)
        if report:
            report.search(results, (time.perf_counter() - started) * 1000)
        print(safety.as_json(results))
    if args.query is not None:
        show(args.query, args.alt, args.also)
    else:
        while True:
            try:
                query = input("Search (empty to quit)> ").strip()
            except EOFError:
                break
            if not query:
                break
            show(query)


def open_router(args):
    """What the options ask to search, with the best this install can do."""
    own = [] if args.no_installed else installed.find()
    indexed = (Path(args.index_dir or Path.home() / ".shaula" / "indices") / "cli_meta.json").is_file()
    # An index can be read without a model: by keyword, by name or by id. Only one named with
    # --index-dir, so that an id a search printed and the one given to --describe mean the same skill.
    without_model = (indexed and args.index_dir
                     and (args.method == "lexical" or args.describe is not None or args.variants is not None))
    if without_model and not (find_spec("numpy") and find_spec("faiss")):
        raise ValueError('Reading an index needs numpy and faiss: pip install "shaula-skill-router[onnx]". '
                         "This request needs no search model.")
    if has_model() or without_model:
        from .router import SkillRouter
        return SkillRouter(index_dir=args.index_dir and os.path.abspath(args.index_dir),
                           user_dir=args.user_dir and os.path.abspath(args.user_dir), own_skills=own)
    if args.index_dir and not indexed:
        raise ValueError(f"No index at {args.index_dir}")
    if args.index_dir:
        raise ValueError("Searching an index needs a search model: install the \"local\" extra, or the \"onnx\" extra "
                         "with SHAULA_ONNX_MODEL set. Leave out --index-dir to search the skills on this machine.")
    if indexed:
        print("No search model: the index in ~/.shaula/indices is not searched, only the skills on this machine.",
              file=sys.stderr)
    router = KeywordLocal(user_skills.together(user_skills.load(args.user_dir), own))
    router._own_skills_only()                 # says so when there is nothing to search
    return router


def main():
    for stream in (sys.stdout, sys.stderr):   # Windows consoles default to a legacy code page
        stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index-dir", help="default: ~/.shaula/indices")
    parser.add_argument("--user-dir", help="skills added with shaula-add; default: ~/.shaula/user-skills")
    parser.add_argument("--no-installed", action="store_true",
                        help="leave out the skills installed for Claude Code and Codex")
    parser.add_argument("--describe", type=int, metavar="ID",
                        help="print the details of one result (source, or input schema and an example)")
    parser.add_argument("--variants", metavar="NAME",
                        help="list every skill with this name, including copies and skills left out of the index")
    add_options(parser)
    args = parser.parse_args()
    report = telemetry.Reporter()
    report.notice()
    try:
        router = open_router(args)
        if args.describe is not None:
            started = time.perf_counter()
            detail = router.describe(args.describe)
            report.get(args.describe, detail, (time.perf_counter() - started) * 1000)
            print(safety.as_json(detail))
        elif args.variants is not None:
            print(safety.as_json(router.variants(args.variants)))
        else:
            with elsewhere():
                run(router, args, report)
    except (RuntimeError, ValueError, FileNotFoundError) as exc:   # no index yet, or a bad id or k: no traceback
        sys.exit(str(exc))
    finally:
        report.flush()


if __name__ == "__main__":
    main()
