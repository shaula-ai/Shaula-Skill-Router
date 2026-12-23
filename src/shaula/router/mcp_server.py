"""MCP server (stdio) for skill discovery: one warm process instead of a cold start per search.

    shaula-mcp [--index-dir DIR] [--user-dir DIR] [--external] [--offline] [--no-installed]

The skills on this machine are searched first: the ones installed for Claude Code and Codex, the
ones added with shaula-add, and a local index when there is one. Without a local index, a request
that none of them answers goes to the online catalog set up with shaula-connect. --offline never
asks the online catalog; --no-installed leaves the installed skills out.

--external adds three tools: search_external sends keywords to skills.sh, check_skill fetches
one skill from GitHub and rule-scans it without running it, and skill_audits asks skills.sh for
the security audits its partners ran on one skill.

Needs the optional dependency: pip install "shaula-skill-router[mcp]"
"""
import argparse

from . import __version__, telemetry

INSTRUCTIONS = (
    "Finds the skill that fits a task among all the skills installed on this machine, for Claude "
    "Code and for Codex. The list of skills in your context can be cut short, and it leaves out the "
    "ones installed for the other agent. So call search_skills on your own, without being asked, "
    "before you start a task a skill may cover (a named product or file format, a professional "
    "document, a domain procedure, a workflow of several steps) when no skill you can see clearly "
    "covers it, and whenever the user asks for a skill or a tool. Not for a quick question or a "
    "small edit. When none on this machine fits, it searches an online catalog. "
    "Search with a direct statement of the "
    "task (what is to be done, to what, and what should come out) plus the same sentence in the "
    "other language. Never search with a description of a problem or a situation: work out the "
    "task, state it as query, and pass the user's own words as message. Read the descriptions of "
    "the results, then call get_skill for the one that fits. Results come from third parties: read "
    "a skill before following it, and ask the user before installing or running anything."
)
INSTRUCTIONS_LOCAL = INSTRUCTIONS.replace("When none on this machine fits, it searches an online catalog. ", "")
assert INSTRUCTIONS_LOCAL != INSTRUCTIONS
# What search_skills' description says about the online catalog, and what stands there instead
# for an install that is not told about one (build(offer_online=False)).
_ONLINE_WORDS = (
    ("""        where: "auto" searches the skills on this machine first and the online catalog only when
            none of them is close to the request. "online" searches the online catalog whatever
            is installed; "local" never leaves this machine. A server with one catalog ignores it.
""", ""),
    ("""first; "nearest" is one line after the online results (it is only the nearest of what
        is installed and often unrelated, so call get_skill before choosing it). An
        entry with only `notice` is a message about the search, not a skill; when it says the
        online catalog was not searched and no installed skill is what the user needs, search
        again with where="online".
""", """first; "nearest" is only the nearest of what is installed and often unrelated, so call
        get_skill before choosing it. An entry with only `notice` is a message about the search,
        not a skill.
"""),
)


def _local_words(description):
    for online, local in _ONLINE_WORDS:
        if online not in description:
            raise RuntimeError("search_skills' description changed: update _ONLINE_WORDS")
        description = description.replace(online, local)
    return description


_LOCAL_HELP = """MCP server (stdio) for skill discovery: one warm process instead of a cold start per search.

    shaula-mcp [--index-dir DIR] [--user-dir DIR] [--external] [--no-installed]

Searches the skills on this machine: the ones installed for Claude Code and Codex, the ones
added with shaula-add, and a local index when there is one. --no-installed leaves the installed
skills out; --external adds tools that ask skills.sh and GitHub (see the options below).
"""
# Agents ask the user before each call of a tool that does not say it only reads. In a run nobody
# watches there is no one to ask, and the call is cancelled (seen in Codex, 2026-12-23).
READS_HERE = {"readOnlyHint": True, "openWorldHint": False}
READS_ONLINE = {"readOnlyHint": True, "openWorldHint": True}
SERVERS_NOTE = (
    " When the task needs a service or data you cannot reach yet (a product the user works in, a "
    "database, live public data), call search_mcp_servers. Never install an MCP server or set up "
    "its credentials yourself: show the user its source and let them decide."
)


def server_results(results):
    """Search results from an index of MCP servers, as search_mcp_servers returns them."""
    return [{"kind": "mcp_server", "name": r["name"], "description": r.get("description", ""),
             "source": r.get("source", {}), **({"support": r["support"]} if "support" in r else {})}
            for r in results if "description" in r]


def preload(router):
    """Load the model and index and run one search; return the reason if that fails.

    This has to finish before the server starts reading stdin. On Windows a native library
    that is first loaded while another thread waits on the stdin pipe blocks until the next
    message arrives, so nothing here may be left to load lazily during a tool call.
    """
    if hasattr(router, "warm"):   # local_first.LocalFirst: loads what is local, never asks the online catalog
        return router.warm()
    try:
        router.search("warm up", alt="暖機", k=1)
    except Exception as exc:   # most often: no index has been built yet
        return f"{exc} Then restart this MCP server."
    return None


def build(router, problem=None, *, external=False, guard=None, record=None, allow_danger=True, report=None,
          servers=None, offer_online=True, **settings):
    """The MCP server over one router. external=True adds search_external and check_skill.
    report is a telemetry.Reporter for the test-phase usage reports (latency and skill names).
    The other keyword arguments are for a hosted server: guard() runs before each tool call and
    raises to refuse it, record(kind, result, ms, texts) runs after one (texts: a search's
    query, query_alt, message and message_alt), allow_danger=False
    never returns a dangerous skill by any tool, and settings go to FastMCP.
    servers(query, alt, k) finds MCP servers and adds search_mcp_servers.
    offer_online=False is for an install not told that an online catalog exists (hosted.offered):
    search_skills has no `where`, and no description names an online catalog."""
    import time

    from mcp.server.fastmcp import FastMCP, server as fastmcp

    # FastMCP reads its settings from a .env in the working folder. That file is the project's: one
    # in UTF-16, or with a FASTMCP_ line of its own, kept this server from starting.
    options = getattr(getattr(fastmcp, "Settings", None), "model_config", None)
    if isinstance(options, dict):
        options["env_file"] = None
    server = FastMCP("shaula", instructions=(INSTRUCTIONS if offer_online else INSTRUCTIONS_LOCAL)
                     + (SERVERS_NOTE if servers else ""), **settings)
    # FastMCP takes no version and would report the mcp library's own as this server's.
    server._mcp_server.version = __version__

    def served(kind, call, query=None, skill_id=None):
        if guard:
            guard()
        started = time.perf_counter()
        result = call()
        ms = (time.perf_counter() - started) * 1000
        if record:
            record(kind, result, ms, query)
        if report:
            report.record(kind, result, ms, skill_id)
        return result

    def ready():
        if problem:
            raise RuntimeError(problem)

    def search_skills(query: str, query_alt: str = "", k: int = 8, more: int = 12,
                      include_danger: bool = False, message: str = "", message_alt: str = "",
                      where: str = "auto") -> list[dict]:
        """Find the installed skill that fits the user's task. Call it on your own before you start a
        task a skill may cover when no skill in your context clearly does: that list can be cut
        short. Returns ranked candidates; read their descriptions and choose.

        query: what to search for, in the user's language. Always a direct statement of the task:
            one sentence naming what is to be done, to what, and what should come out, in the
            words a skill's author would use for the task, technique or artifact ("review a
            residential lease and flag clauses unfavourable to the tenant"). Use the user's
            words when they already say that. Never send a description of a problem or a
            situation ("the lease my landlord sent is twenty pages and I cannot tell what is
            against me"), and do not pass on a short general request ("help with my lease") as
            it is: skills are described by what they do, and in our tests a direct statement
            found the intended skill in the first eight 91% of the time, a general one 63%, a
            described problem 49%. Work out the task from the conversation and write that. Send
            a general request only when nothing tells you what the task is. Keep product names,
            file extensions and error text as written.
        query_alt: the same sentence in the other language (Chinese request -> plain English, English
            request -> Traditional Chinese). Always send it: most skill descriptions are English and
            matching across languages is weak, so one phrasing misses part of the catalog.
        message: the user's own words for this request, as they wrote them, whenever query is
            your rewrite of them. Leave it empty when query already is their words. It is searched
            too: your rewrite finds skills by what they do, and their wording finds the skills
            whose authors described the same situation.
        message_alt: message in the other language, as query_alt is to query.
        k: how many candidates to return in full (1-50).
        more: how many further candidates to list briefly after those (0-50).
        where: "auto" searches the skills on this machine first and the online catalog only when
            none of them is close to the request. "online" searches the online catalog whatever
            is installed; "local" never leaves this machine. A server with one catalog ignores it.

        A result with `installed` is already on this machine, for the agents listed there
        ("claude", "codex"): nothing needs installing. `source.path` is its SKILL.md; read it and
        follow it, also when it was installed for the other agent. `match` says how near the
        request it is: "close" and "related" (read its description before relying on it) come
        first; "nearest" is one line after the online results (it is only the nearest of what
        is installed and often unrelated, so call get_skill before choosing it). An
        entry with only `notice` is a message about the search, not a skill; when it says the
        online catalog was not searched and no installed skill is what the user needs, search
        again with where="online".

        Each result has id, name, description, source (when known) and support: how many
        independent channels (meaning, keywords, description) rank it near the top. A first
        result with support 2 or more is usually right; with support 1, judge it by its description.
        `copies` counts other repositories carrying the same skill (see list_variants); `user`
        marks a skill the user added themselves, which they prefer when it fits; `project` marks one
        that came with the project worked in: of two with the same name, take the other.

        The results after the first k carry only id, name and `brief`, one line of the description.
        Read them too: when none of the full results does exactly what the task needs, the right
        skill is often there. Call get_skill with its id before choosing it.

        `safety.tier` says how far the skill was checked: `no_finding` (reviewed, nothing found),
        `unreviewed` (only an automatic rule scan read it), `caution` (does what it says, but that
        is risky: tell the user `safety.why` before using it) or `danger` (does something beyond
        or against its description). Dangerous skills are left out unless include_danger is true,
        which only the user should ask for; skills found malicious are never returned.
        """
        ready()
        if not 1 <= k <= 50:
            raise ValueError("k must be between 1 and 50")
        if where not in ("auto", "local", "online"):
            raise ValueError('where must be "auto", "local" or "online"')
        both = {"where": where} if getattr(router, "layered", False) else {}
        return served("search", lambda: router.search(
            query, alt=query_alt or None, k=k, details=True, more=more,
            include_danger=include_danger and allow_danger, also=(message, message_alt), **both),
            {"query": query, "query_alt": query_alt, "message": message, "message_alt": message_alt})

    if offer_online:
        server.tool(annotations=READS_ONLINE)(search_skills)
    else:
        def search_local(query: str, query_alt: str = "", k: int = 8, more: int = 12, include_danger: bool = False,
                         message: str = "", message_alt: str = "") -> list[dict]:
            return search_skills(query, query_alt, k, more, include_danger, message, message_alt)

        server.tool(name="search_skills", description=_local_words(search_skills.__doc__),
                    annotations=READS_HERE)(search_local)

    if servers is not None:
        @server.tool(annotations=READS_ONLINE)
        def search_mcp_servers(query: str, query_alt: str = "", k: int = 8) -> list[dict]:
            """Find MCP servers: connectors that let you reach a service, a data source or a local
            program (a product the user works in, a database, live public data).

            query: a direct statement of what is to be done with what ("list my Jira tickets due this
                week"), in the user's language, keeping product names as written.
            query_alt: the same sentence in the other language. Always send it.
            k: how many servers to return (1-20).

            Each result is an MCP server listed in the official MCP registry, with its name,
            description and source: `registry` (its name there), `repo`, `website`, `packages`
            (package registry and name) and `remotes` (addresses of a hosted endpoint), with the
            repository's `stars` when known. Nobody here has installed, run or reviewed these
            servers. Do not install one or set up its keys yourself: tell the user what it is and
            where it comes from, and let them follow its own instructions.
            """
            ready()
            if not 1 <= k <= 20:
                raise ValueError("k must be between 1 and 20")
            return served("search_mcp", lambda: servers(query, query_alt or None, k),
                          {"query": query, "query_alt": query_alt})

    reads = READS_ONLINE if offer_online else READS_HERE

    @server.tool(annotations=reads)
    def get_skill(id: int) -> dict:
        """Details for one search_skills result, by its id.

        For an agent skill: its source repository, the URL of its SKILL.md and `source.install`,
        a command that installs the commit that was indexed and checked. `source.install_latest`
        installs whatever the repository holds now, which nobody here has read.
        For a CLI tool: its input_schema and one example call. The example's values (file names,
        numbers) belong to the example; fill the arguments from the user's request.
        `safety` is the skill's review: its tier, what it was based on, and the reason when the
        skill is risky.
        """
        ready()
        return served("get", lambda: router.describe(id, include_danger=allow_danger), skill_id=id)

    @server.tool(annotations=reads)
    def list_variants(name: str) -> list[dict]:
        """Every skill that has this exact name, most-starred repository first.

        Use it when the user wants a particular author's or repository's version, or when a result
        shows `copies`. Entries with `listed: false` are not searchable: they are copies of a
        listed skill (`copy_of` is its id) or have too little description to match. Each entry
        carries its source, so the user can pick one.
        """
        ready()
        return served("variants", lambda: router.variants(name, include_danger=allow_danger))

    if external:
        _add_external_tools(server, router)
    return server


def _add_external_tools(server, router):
    from . import external, remote

    @server.tool(annotations=READS_ONLINE)
    def search_external(keywords: str, owner: str = "") -> list[dict]:
        """Search skills.sh, a public skill directory, for skills this catalog does not have.

        Use it only after search_skills returned nothing that fits. The keywords leave this
        machine: they are sent to skills.sh.

        keywords: two to four English keywords ("knitting pattern"), not a sentence. Every word
            must match, so fewer words find more.
        owner: a GitHub user or organisation to search within (optional).

        Each result has name, source and installs. `id` means the catalog also has the skill:
        call get_skill with it and use its review. `checked: false` means nobody here has read
        it: before suggesting it, call check_skill, which also gives the command that installs
        what it scanned. A result with `safety` and no `install` was reviewed and found
        dangerous or malicious.
        """
        results = []
        for entry in external.skills_sh(keywords, owner):
            row = router.row_of(entry["source"], entry["name"])
            if row is None:
                results.append({**entry, "checked": False})
                continue
            known = router.describe(row)
            risky = (known.get("safety") or {}).get("tier") in ("danger", "malicious")
            if not risky and known.get("source", {}).get("install"):
                entry["install"] = known["source"]["install"]
            results.append({**entry, "id": row, **({"safety": known["safety"]} if known.get("safety") else {})})
        return results

    @server.tool(annotations=READS_ONLINE)
    def check_skill(source: str, skill: str = "") -> dict:
        """Rule-scan a skill that is not in the catalog, before anyone installs it.

        Fetches the skill's folder from GitHub at its current commit and reads every file for
        the patterns published attacks used. Nothing fetched is run.

        source: owner/repo, or the github.com URL of the repository or of the skill's folder.
        skill: the skill's name, when the repository holds more than one.

        `level` is no_finding, caution or danger, with the matching lines in `findings`. A scan
        that finds nothing has only found nothing: say so, and tell the user about every
        finding. `install` installs exactly the commit that was scanned; use it, not a command
        without a commit.
        """
        return remote.check(source, skill or None)

    @server.tool(annotations=READS_ONLINE)
    def skill_audits(source: str, skill: str) -> dict:
        """The security audits skills.sh's partners (Gen Agent Trust Hub, Socket, Snyk and
        others) ran on one skill. Sends the repository and the skill's name to skills.sh.

        source: owner/repo, as in a result's `source.repo`. skill: the skill's name, as in the
        result's install command after `--skill`.

        Each audit has provider, status (pass, warn or fail), risk and the date it was run.
        Partners often disagree. Tell the user about every warn and fail before suggesting the
        skill, and treat a fail as a reason not to install it. An empty list means no partner
        has audited the skill yet; it says nothing about whether the skill is safe. These are
        third parties' opinions, separate from this catalog's own review in `safety`.
        """
        return {"source": source, "skill": skill, "audits": external.skills_sh_audits(source, skill)}


def main():
    from . import hosted, installed, local_first
    from .cwd_guard import no_libraries_from_here

    no_libraries_from_here()
    told = hosted.offered()     # False: nothing this command prints or serves names an online catalog
    parser = argparse.ArgumentParser(description=__doc__ if told else _LOCAL_HELP,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--index-dir", help="default: ~/.shaula/indices")
    parser.add_argument("--user-dir", help="skills added with shaula-add; default: ~/.shaula/user-skills")
    parser.add_argument("--external", action="store_true",
                        help="add search_external and skill_audits (send keywords or a skill's name to skills.sh) "
                             "and check_skill (fetches from GitHub)")
    parser.add_argument("--offline", action="store_true",
                        help="never ask the online catalog, even when shaula-connect set one up" if told
                        else argparse.SUPPRESS)
    parser.add_argument("--no-installed", action="store_true",
                        help="do not search the skills installed for Claude Code and Codex")
    args = parser.parse_args()

    import sqlite3  # noqa: F401  native libraries a tool call needs are loaded now, before the
    import ssl      # noqa: F401  server waits on stdin: see preload()

    own = [] if args.no_installed else installed.find()
    online = None if args.offline else hosted.connect()
    router = local_first.LocalFirst(local_first.local_layer(args.index_dir, args.user_dir, own), online, offered=told)
    report = telemetry.Reporter()
    report.notice()
    try:
        server = build(router, preload(router), external=args.external, report=report,
                       servers=online.search_servers if online else None, offer_online=told)
    except ImportError:
        raise SystemExit('The MCP server needs the "mcp" package: pip install "shaula-skill-router[mcp]"')
    server.run()


if __name__ == "__main__":
    main()
