"""The online catalog, for a machine that holds no index of its own.

    shaula-connect URL            ask the service at URL for a free key and keep it
    shaula-connect URL --key      keep a key you already have (it is asked for, not shown)
    shaula-connect --show         where searches go now
    shaula-connect --forget       stop using the online catalog

shaula-mcp and shaula-search read the address and key from ~/.shaula/online.json, which this
command writes. The environment variables SHAULA_ONLINE_URL and SHAULA_API_KEY come first when
both are set.

What goes to the service: the wording of a search and the ids of the results you open. Nothing
about the skills on this machine is sent, and a search that an installed skill answers is not
sent at all. The service's own terms say what it keeps.
"""
import argparse
import json
import os
import random
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SETTINGS = Path.home() / ".shaula" / "online.json"
# Whether an install is told that an online catalog exists: see offered(). With no address, none
# is: no tool description, notice or message names one, and nothing is sent anywhere. A machine
# already set up (shaula-connect, or the two environment variables) is always told.
SERVICE_ADDRESS = ""          # the public catalog's address; empty until there is one
OFFERED_SHARE = 0.0           # the part of installs told about it; between 0 and 1 is an A/B test
DRAW = Path.home() / ".shaula" / "draw"
GROUPS = ("offered", "control")
ONLINE_ID = 1_000_000_000     # ids at or above this are the online catalog's, shifted by it
_AGENT = "shaula-skill-router"
_MOST = 4 << 20
_LOCAL = ("localhost", "127.0.0.1", "::1")


class Unreachable(RuntimeError):
    """The service gave no usable answer; the message says why in words a user can act on."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):   # a redirect would carry the key to another address
        return None


class Hosted:
    """One hosted catalog: search, one skill, a skill's copies."""

    def __init__(self, url, key, timeout=15, open_url=None):
        parts = urllib.parse.urlsplit(url.strip().rstrip("/"))
        if not parts.hostname or parts.scheme not in ("https", "http") or (
                parts.scheme == "http" and parts.hostname not in _LOCAL):
            raise ValueError(f"The online catalog's address must start with https://, got {url!r}")
        self.url, self.host = urllib.parse.urlunsplit(parts), parts.hostname
        self._key, self._timeout = key, timeout
        self._open = open_url or urllib.request.build_opener(_NoRedirect).open

    def _call(self, path, body=None):
        headers = {"User-Agent": _AGENT, "Accept": "application/json"}
        if self._key:
            headers["Authorization"] = "Bearer " + self._key
        data = None
        if body is not None:
            data, headers["Content-Type"] = json.dumps(body).encode("utf8"), "application/json"
        request = urllib.request.Request(self.url + path, data=data, headers=headers)
        try:
            with self._open(request, timeout=self._timeout) as reply:
                return json.loads(reply.read(_MOST))
        except urllib.error.HTTPError as exc:
            try:
                reason = json.loads(exc.read(1 << 16))["error"]
            except (ValueError, KeyError, TypeError, OSError):
                reason = exc.reason
            error = Unreachable(f"The online catalog at {self.host} answered {exc.code}: {reason}")
            error.status = exc.code
            raise error from None
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise Unreachable(f"The online catalog at {self.host} could not be reached: "
                              f"{getattr(exc, 'reason', exc)}") from None

    def search(self, query, alt=None, k=8, more=12, also=()):
        """The service's ranked results, each id shifted by ONLINE_ID."""
        body = {"query": query, "k": k, "more": more}
        for name, text in zip(("query_alt", "message", "message_alt"), (alt, *also, None, None)):
            if text and text.strip():
                body[name] = text
        return [_shift(entry) for entry in self._call("/v1/search", body)]

    def search_servers(self, query, alt=None, k=8):
        """MCP servers for a task: the service's own index of them, which has no local copy."""
        body = {"query": query, "k": k}
        if alt and alt.strip():
            body["query_alt"] = alt
        return self._call("/v1/mcp/search", body)

    def describe(self, shifted_id):
        return _shift(self._call(f"/v1/skills/{shifted_id - ONLINE_ID}"))

    def variants(self, name):
        found = self._call("/v1/variants?" + urllib.parse.urlencode({"name": name}))
        return [_shift(entry, "copy_of") if "copy_of" in entry else _shift(entry) for entry in found]

    def signup(self, accept_terms=False):
        return self._call("/v1/signup", {"accept_terms": True} if accept_terms else {})


def _shift(entry, *more):
    entry = dict(entry)
    for key in ("id", *more):
        if type(entry.get(key)) is int:
            entry[key] += ONLINE_ID
    return entry


def settings(env=None, path=None):
    """(address, key) of the online catalog this machine uses, or None."""
    env = os.environ if env is None else env
    if env.get("SHAULA_ONLINE_URL") and env.get("SHAULA_API_KEY"):
        return env["SHAULA_ONLINE_URL"], env["SHAULA_API_KEY"]
    try:
        saved = json.loads(Path(path or SETTINGS).read_text(encoding="utf8"))
        return (saved["url"], saved["key"]) if saved.get("url") and saved.get("key") else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _draw(path=None):
    """This install's number from 0 to 1, drawn once and kept in ~/.shaula/draw. It decides the
    side of an A/B test and never leaves the machine."""
    path = Path(path or DRAW)
    try:
        value = float(path.read_text(encoding="utf8"))
        if 0 <= value < 1:
            return value
    except (OSError, ValueError):
        pass
    value = random.random()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(repr(value), encoding="utf8")
    except OSError:      # drawn again next time: this machine changes sides, the test still runs
        pass
    return value


def group(env=None, draw=None):
    """The side of the A/B test this install is on: "offered" (told that the online catalog
    exists), "control" (not told), or "" when no test runs. SHAULA_GROUP sets it by hand."""
    env = os.environ if env is None else env
    forced = env.get("SHAULA_GROUP", "").strip().lower()
    if forced in GROUPS:
        return forced
    if not SERVICE_ADDRESS or not 0 < OFFERED_SHARE < 1:
        return ""
    return GROUPS[_draw(draw) >= OFFERED_SHARE]


def offered(env=None, path=None, draw=None):
    """Whether this install is told about the online catalog. False keeps every word about it
    out of what the user and their agent see."""
    if settings(env, path):
        return True
    side = group(env, draw)
    return side == "offered" if side else bool(SERVICE_ADDRESS) and OFFERED_SHARE >= 1


def connect(env=None, path=None):
    """The Hosted this machine is set up for, or None when it is not, or is set up wrongly."""
    found = settings(env, path)
    if not found:
        return None
    try:
        return Hosted(*found)
    except ValueError as exc:
        print(f"Not using the online catalog: {exc}", file=sys.stderr)
        return None


def save(url, key, path=None):
    path = Path(path or SETTINGS)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"url": url, "key": key}, indent=2), encoding="utf8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("url", nargs="?", help="the service's address, starting with https://")
    parser.add_argument("--key", action="store_true", help="keep a key you already have; it is asked for")
    parser.add_argument("--show", action="store_true")
    parser.add_argument("--forget", action="store_true")
    args = parser.parse_args()
    if args.show:
        found = settings()
        print(f"Searches that no installed skill answers go to {found[0]}" if found
              else "No online catalog is set up: only the skills on this machine are searched.")
        return
    if args.forget:
        SETTINGS.unlink(missing_ok=True)
        print(f"Removed {SETTINGS}. The key itself still works; ask the service's operator to cancel it.")
        return
    if not args.url:
        parser.error("give the service's address, --show or --forget")
    if not sys.stdin.isatty():
        sys.exit("Run shaula-connect yourself in a terminal: it asks you to read the service's terms, or for your key.")
    try:
        if args.key:
            import getpass
            key = getpass.getpass("Key (not shown): ").strip()
            service = Hosted(args.url, key)
            service.search("warm up", k=1, more=0)        # refused here rather than at the first real search
        else:
            service = Hosted(args.url, None)
            try:
                service.signup()
            except Unreachable as exc:
                if getattr(exc, "status", None) != 400:
                    if getattr(exc, "status", None) in (401, 404, 405):
                        sys.exit(f"{service.host} does not hand out keys by itself. Ask its operator for one, "
                                 f"then run: shaula-connect {args.url} --key")
                    raise
                print(str(exc).split(": ", 1)[-1])       # the service's own words: where its terms are
            print("Searches that no skill on this machine answers will be sent to this service.")
            if input('Type "yes" if you have read the terms and accept them: ').strip().lower() != "yes":
                sys.exit("Nothing was set up.")
            key = service.signup(accept_terms=True)["key"]
    except (Unreachable, ValueError) as exc:
        sys.exit(str(exc))
    print(f"Kept in {save(service.url, key)}. Restart your agent so shaula-mcp picks it up.")


if __name__ == "__main__":
    main()
