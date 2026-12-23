"""The search model in a process of its own, so the MCP server answers at once.

Loading the model takes a quarter of a minute or more, and agents give a server a fixed time to
start (Codex 10 seconds, Claude Code 30). So shaula-mcp starts in about a second and hands the
searching to this process, which loads the model while the agent goes on; the first search
waits for it. It cannot be a thread: on Windows a native library loaded while another thread
waits on the stdin pipe stalls until the next message arrives, and this process has pipes of its
own instead of the server's stdin.

The two talk in lines of JSON over the child's stdin and stdout: a request {"call": NAME, ...}
gets {"ok": RESULT} or {"error": TEXT, "kind": EXCEPTION NAME}.

A process that ended (Ctrl+C in a console reaches it too) is started again by the next request.
"""
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

from .cwd_guard import elsewhere

# Not "python -m": that puts the working folder first on the import path. An agent's working folder
# is the project it is in, so a random.py or numpy.py in a project was run by the search process
# (0.3.0 to 0.3.3). "-c" puts the same folder there as "", which is taken out before any import.
# Last on the path comes the folder this package was loaded from, for a program that found it by
# changing sys.path itself.
_START = ("import sys; sys.path[:] = [p for p in sys.path if p] + sys.argv[1:]; "
          "from shaula.router.worker import main; main()")


class Worker:
    """What local_first.LocalFirst asks of a router, answered by the search process."""

    def __init__(self, index_dir=None, user_dir=None, own_skills=(), command=None):
        self._lock, self._scores, self._closed = threading.Lock(), {}, False
        self._command = command or [sys.executable, "-c", _START, str(Path(__file__).resolve().parents[2])]
        self._setup = {"index_dir": index_dir and os.path.abspath(index_dir),      # it works in another folder
                       "user_dir": user_dir and os.path.abspath(user_dir),
                       "own_skills": list(own_skills)}
        self._start()

    def _start(self):
        self._process = subprocess.Popen(
            self._command, stdin=subprocess.PIPE, stdout=subprocess.PIPE)   # stderr is shared: what it says reaches the user
        try:
            self._send(self._setup)
        except OSError:
            pass                              # it ended at once; the first request finds that out

    def _send(self, message):
        self._process.stdin.write(json.dumps(message).encode("utf8") + b"\n")
        self._process.stdin.flush()

    def _let_go(self):
        self._process.kill()
        for pipe in (self._process.stdin, self._process.stdout):
            try:
                pipe.close()
            except OSError:
                pass

    def _ask(self, message):
        """The reply to one request, or nothing when the process has ended."""
        try:
            self._send(message)
            line = self._process.stdout.readline()
        except (OSError, ValueError):         # ValueError: its pipes were closed below
            return b""
        except BaseException:                 # interrupted while waiting: the next request must not read this reply
            self._let_go()
            raise
        return line if line.endswith(b"\n") else b""

    def _call(self, call, **request):
        with self._lock:
            line = self._ask({"call": call, **request})
            if not line and self._closed:
                raise RuntimeError("The search process was closed.")
            if not line:
                self._let_go()
                self._start()
                line = self._ask({"call": call, **request})
            if not line:
                raise RuntimeError("The search process stopped, and stopped again when it was started anew.")
        reply = json.loads(line)
        if "error" in reply:
            raise (ValueError if reply.get("kind") == "ValueError" else RuntimeError)(reply["error"])
        return reply["ok"]

    def warm_later(self):
        """Start loading the model now, without waiting for it; a search waits its turn."""
        def warm():
            try:
                self._call("warm")
            except (RuntimeError, ValueError):
                pass                      # the first search meets the same failure and reports it
        threading.Thread(target=warm, daemon=True).start()

    def _own_skills_only(self):
        return self._call("own_only")

    def search(self, query, **options):
        options["also"] = list(options.get("also") or ())
        found = self._call("search", query=query, options=options)
        self._scores = {int(row): score for row, score in found["scores"].items()}
        return found["rows"]

    def closeness(self, row, texts):
        """Measured with the search that returned the row: one question to the process, not twenty."""
        return self._scores.get(row, -1.0)

    def describe(self, row, include_danger=True):
        return self._call("describe", row=row, include_danger=include_danger)

    def variants(self, name, include_danger=True):
        return self._call("variants", name=name, include_danger=include_danger)

    def row_of(self, repo, name):
        return self._call("row_of", repo=repo, name=name)

    def close(self):
        self._closed = True
        try:
            self._process.stdin.close()
            self._process.wait(5)
        except (OSError, subprocess.TimeoutExpired):
            self._process.kill()


def answer(router, request):
    call = request["call"]
    if call == "own_only":
        return router._own_skills_only()
    if call == "warm":
        router.search("warm up", alt="暖機", k=1)
        return True
    if call == "search":
        options = request["options"]
        rows = router.search(request["query"], **options)
        texts = [request["query"], options.get("alt"), *options.get("also", ())]
        return {"rows": rows, "scores": {str(row["id"]): router.closeness(row["id"], texts)
                                         for row in rows if "id" in row}}
    if call == "describe":
        return router.describe(request["row"], include_danger=request["include_danger"])
    if call == "variants":
        return router.variants(request["name"], include_danger=request["include_danger"])
    if call == "row_of":
        return router.row_of(request["repo"], request["name"])
    raise ValueError(f"Unknown call {call!r}")


def main():
    try:
        with elsewhere():
            serve()
    except KeyboardInterrupt:             # Ctrl+C in the console the program runs in
        pass


def serve():
    requests, replies = sys.stdin.buffer, sys.stdout.buffer
    sys.stdout = sys.stderr               # a library that prints must not break the conversation
    setup = json.loads(requests.readline())
    from .router import SkillRouter

    router = SkillRouter(index_dir=setup["index_dir"], user_dir=setup["user_dir"], own_skills=setup["own_skills"])
    for line in requests:
        try:
            reply = {"ok": answer(router, json.loads(line))}
        except Exception as exc:          # every failure goes back as words; the process keeps serving
            reply = {"error": str(exc), "kind": type(exc).__name__}
        try:
            replies.write(json.dumps(reply).encode("utf8") + b"\n")
            replies.flush()
        except OSError:                   # the program that asked has ended
            return


if __name__ == "__main__":
    main()
