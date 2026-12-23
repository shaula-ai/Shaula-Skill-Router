"""Console commands whose libraries an install may lack: they say which extra brings them."""
import sys
from importlib import import_module

from .cwd_guard import no_libraries_from_here


def _run(module, extra):
    no_libraries_from_here()
    try:
        import_module(f"{__package__}.{module}").main()
    except ModuleNotFoundError as exc:
        if (exc.name or "").startswith("shaula"):
            raise
        sys.exit(f'This command needs {exc.name}: pip install "shaula-skill-router[{extra}]"')


def build_index():
    _run("build_index", "local")


def refresh():
    _run("refresh", "local")


def autoupdate():
    _run("autoupdate", "online")


def online():
    _run("online", "online")
