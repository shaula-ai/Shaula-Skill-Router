"""Keeps what lies in the working folder from being run.

An agent starts these commands in the project it works in, and a project can come from anyone.
Windows looks for programs and for libraries in the working folder as well, macOS for libraries.
"""
import os
from contextlib import contextmanager

_FOLDERS = ("SHAULA_ONNX_MODEL", "SHAULA_CACHE_DIR", "HF_HOME", "HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE", "XDG_CACHE_HOME",
            "SENTENCE_TRANSFORMERS_HOME")


def program(name):
    """Where PATH has this program. Windows looks in the working folder first, so a git.exe in a
    project was run when a skill was scanned from there (up to 0.3.3)."""
    if os.name != "nt" or os.path.dirname(name):
        return name
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        found = os.path.join(folder.strip('"'), name if name.lower().endswith(".exe") else name + ".exe")
        if os.path.isabs(found) and os.path.isfile(found):
            return found
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), name + "-is-not-on-PATH")


def no_libraries_from_here():
    """Take the working folder out of where this process looks for DLLs. Not the processes it starts:
    each that loads the model calls this itself."""
    if os.name == "nt":
        import ctypes
        ctypes.windll.kernel32.SetDllDirectoryW("")


@contextmanager
def elsewhere():
    """Load and use the search model away from the project's folder: in the home folder. Pillow, which
    sentence-transformers uses when it is there, asks for the fribidi library by its bare name, and a
    folder named like the model would be taken for it. Paths must be absolute before this."""
    no_libraries_from_here()
    for name in _FOLDERS:
        if os.environ.get(name, "").strip():
            os.environ[name] = os.path.abspath(os.path.expandvars(os.path.expanduser(os.environ[name].strip())))
    before = None
    try:
        before = os.getcwd()
        os.chdir(os.path.expanduser("~"))
    except OSError:              # no home folder, or a working folder that was deleted
        pass
    try:
        yield
    finally:
        try:
            if before is not None:
                os.chdir(before)
        except OSError:          # the folder was deleted meanwhile; nothing needs it any more
            pass
