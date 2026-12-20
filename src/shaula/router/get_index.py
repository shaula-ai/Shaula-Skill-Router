"""Install a packed index, so search works without building one.

    shaula-get-index SOURCE --sha256 HEX [--index-dir DIR]

SOURCE is a .zip made by benchmark/pack_index.py: a file, or an https URL of one. The archive is
checked against the SHA-256 published with it before anything is unpacked: an index holds
binary files that the search libraries load as they are, so only install one whose checksum
comes from a place you trust. It goes to ~/.shaula/indices, where shaula-search and shaula-mcp
look by default; the index that was there is kept beside it as indices.previous.
"""
import argparse
import hashlib
import re
import shutil
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

DEFAULT_DIR = Path.home() / ".shaula" / "indices"
# The files an index is made of, and the two that say whose skills it lists (NOTICE.txt,
# SOURCES.tsv). Nothing else in an archive is unpacked.
FILES = re.compile(r"(?:cli_index\.faiss|example_index\.faiss|trigger_index\.faiss|cli_meta\.json|example_meta\.json|"
                   r"trigger_meta\.json|model_info\.json|lexical\.sqlite|unlisted\.sqlite|description-[0-9a-f]{64}\.npy|"
                   r"NOTICE\.txt|SOURCES\.tsv)")
MAX_BYTES = 8 << 30


def _download(url, target):
    if not url.startswith("https://"):
        raise ValueError("Only https URLs are fetched")
    with urllib.request.urlopen(url, timeout=60) as reply, open(target, "wb") as out:
        shutil.copyfileobj(reply, out, 1 << 20)


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        for block in iter(lambda: file.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def install(source, expected, index_dir=None):
    """Verify the archive and replace the index folder with its contents. Returns the folder."""
    index_dir = Path(index_dir or DEFAULT_DIR)
    index_dir.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=index_dir.parent, prefix="index-") as temp:
        archive = Path(source).expanduser()
        if re.match(r"https?://", source):
            archive = Path(temp) / "index.zip"
            _download(source, archive)
        elif not archive.is_file():
            raise ValueError(f"Not found: {source}")
        found = sha256(archive)
        if found != expected.strip().lower():
            raise ValueError(f"Checksum mismatch: the archive is {found}, expected {expected}. Nothing was installed.")
        fresh = Path(temp) / "fresh"
        fresh.mkdir()
        with zipfile.ZipFile(archive) as packed:
            entries = packed.infolist()
            bad = [e.filename for e in entries if not FILES.fullmatch(e.filename)]
            if bad or sum(e.file_size for e in entries) > MAX_BYTES:
                raise ValueError(f"Not an index archive: unexpected entries {bad[:5]} or more than {MAX_BYTES >> 30} GB")
            if not {"cli_meta.json", "cli_index.faiss"} <= {e.filename for e in entries}:
                raise ValueError("Not an index archive: cli_meta.json or cli_index.faiss is missing")
            for entry in entries:       # names are checked above: plain file names, no folders
                with packed.open(entry) as data, open(fresh / entry.filename, "wb") as out:
                    shutil.copyfileobj(data, out, 1 << 20)
        previous = index_dir.with_name(index_dir.name + ".previous")
        if index_dir.exists():
            shutil.rmtree(previous, ignore_errors=True)
            index_dir.rename(previous)
        fresh.rename(index_dir)
    return index_dir


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("source", help="a .zip made by benchmark/pack_index.py, or an https URL of one")
    parser.add_argument("--sha256", required=True, help="the checksum published with the archive")
    parser.add_argument("--index-dir", help="default: ~/.shaula/indices")
    args = parser.parse_args()
    try:
        folder = install(args.source, args.sha256, args.index_dir)
    except (ValueError, OSError, zipfile.BadZipFile) as exc:
        sys.exit(str(exc))
    print(f"Index installed in {folder}. Restart a running shaula-mcp server to use it.")


if __name__ == "__main__":
    main()
