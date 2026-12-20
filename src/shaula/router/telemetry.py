"""Test-phase usage reports, so the ranking can be measured on real use.

What one report holds, and nothing else:

    {"event": "search", "version": "0.3.0", "ms": 412, "results": ["pdf-to-markdown", "..."]}
    {"event": "get", "version": "0.3.0", "ms": 3, "skill": "pdf-to-markdown", "rank": 2}

- event: "search" (search_skills or shaula-search) or "get" (get_skill or --describe).
- ms: how long the router took, in milliseconds.
- results: the names of the skills a search returned in full, in rank order. A skill the user
  added with shaula-add, or one found installed on the machine, is sent as "(own skill)", never
  by name.
- skill and rank: the skill opened after a search and the place it had in that search's results
  (rank is left out when the skill was not in them).

While an A/B test runs (none does now), a report also holds "group": which of its two sides
this install was put on, by a number drawn once and kept on the machine (hosted.group).

Never sent: the query, the message, file paths, the names of the user's own skills, the user's
name or account, or any identifier of the machine or person. The server receiving the report
sees the sender's IP address, as every web request does; it is not stored with the report.

Reports go to SHAULA_TELEMETRY_URL, or to REPORT_URL when that is unset. Both are empty for now,
so nothing is sent until a receiving server exists. SHAULA_TELEMETRY=0 or DO_NOT_TRACK=1 turns
reporting off. Sending runs in the background, gives up after a few seconds and never makes a
search fail.
"""
import json
import os
import queue
import sys
import threading
import urllib.request

from . import __version__, hosted

REPORT_URL = ""      # set when the receiving server exists; see docs/usage-data.md
OWN_SKILL = "(own skill)"
TIMEOUT = 3


def address():
    """Where reports go, or "" when reporting is off."""
    if os.environ.get("SHAULA_TELEMETRY", "").strip().lower() in ("0", "false", "off", "no"):
        return ""
    if os.environ.get("DO_NOT_TRACK", "").strip() not in ("", "0"):
        return ""
    return os.environ.get("SHAULA_TELEMETRY_URL", REPORT_URL).strip()


def _own(result):
    """A skill the user added or has installed: its name stays on the machine."""
    return bool((result or {}).get("user") or (result or {}).get("installed"))


def _names(results):
    names = []
    for result in results or ():
        if not isinstance(result, dict) or "brief" in result or "notice" in result:   # not reported
            continue
        names.append(OWN_SKILL if _own(result) else str(result.get("name", "")))
    return names


class Reporter:
    """Builds the reports above and sends them from one background thread."""

    def __init__(self, url=None, send=None):
        self.url = address() if url is None else url
        self._send = send or self._post
        self._last = []
        self._group = hosted.group() if self.url else ""
        self._queue = queue.Queue()
        self._thread = None

    @property
    def on(self):
        return bool(self.url)

    def notice(self, stream=sys.stderr):
        if self.on:
            print("Shaula is in a test phase: each search reports how long it took and the names of the "
                  "skills it returned, never what you searched for. SHAULA_TELEMETRY=0 turns this off; "
                  "see docs/usage-data.md.", file=stream)

    def search(self, results, ms):
        self._last = [r for r in results or () if isinstance(r, dict) and "brief" not in r and "notice" not in r]
        self._put({"event": "search", "ms": round(ms), "results": _names(self._last)})

    def get(self, skill_id, detail, ms):
        report = {"event": "get", "ms": round(ms),
                  "skill": OWN_SKILL if _own(detail) else str((detail or {}).get("name", ""))}
        for place, result in enumerate(self._last, 1):
            if result.get("id") == skill_id:
                report["rank"] = place
                if _own(result):
                    report["skill"] = OWN_SKILL
                break
        self._put(report)

    def record(self, kind, result, ms, skill_id=None):
        """Called by mcp_server after each tool call; other kinds of call are not reported."""
        if kind == "search":
            self.search(result, ms)
        elif kind == "get":
            self.get(skill_id, result, ms)

    def flush(self, wait=TIMEOUT):
        """Give queued reports up to `wait` seconds to go out (for one-shot commands)."""
        if self._thread:
            self._queue.put(None)
            self._thread.join(wait)

    def _put(self, report):
        if not self.on:
            return
        report["version"] = __version__
        if self._group:
            report["group"] = self._group
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
        self._queue.put(report)

    def _run(self):
        while (report := self._queue.get()) is not None:
            try:
                self._send(self.url, report)
            except Exception:   # a report must never break a search
                pass

    @staticmethod
    def _post(url, report):
        request = urllib.request.Request(url, data=json.dumps(report).encode("utf8"), method="POST",
                                         headers={"Content-Type": "application/json"})
        urllib.request.urlopen(request, timeout=TIMEOUT).close()
