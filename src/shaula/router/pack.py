"""Seal a whole index into one encrypted file, and open it again to search from.

    shaula-pack INDEX OUT.spx [--key PASSPHRASE | --key-file FILE]
    shaula-pack --check OUT.spx [--key ...]          verify it opens, print what it holds

A `.spx` file is the vectors (the weights) and the metadata and trigger phrases (the judgement)
of one index, each compressed, then sealed together under one AES-256-GCM key. On disk it is a
magic string, a random salt, and one opaque run of ciphertext: no file names, no field
boundaries, nothing to parse, and it will not open without the key or if a single byte was
changed. The key is derived from a passphrase with scrypt; pass the same passphrase to open it.

What sealing does and does not do: it stops the file being copied, read or taken apart as it
sits. It cannot make an index that runs on someone else's machine impossible to extract -- to
search, the weights are decrypted into memory, and anyone who can run the search can, with
effort, recover them from there. If the passphrase ships with the public reader it is not
hard to find; real protection needs the key to live off the machine (a licence server). Treat
this as a lock on the package, not as copy protection.

`SkillRouter` opens a `.spx` with `SkillRouter(pack=path, pack_key=passphrase)`: the large vector
files are decrypted straight into memory and never touch the disk; only the two small SQLite
side files are written to a private temporary folder that is deleted when the process ends.
"""
import argparse
import getpass
import io
import json
import os
import struct
import sys
import zlib
from pathlib import Path

MAGIC = b"SHAULA\x01\x00"
_SCRYPT = {"n": 1 << 15, "r": 8, "p": 1}
_KEYLEN = 32
_HEADER_AAD = b"shaula-pack/header"
# The files an index is made of, in the order they are sealed. Mirrors get_index.FILES; nothing
# else in an index folder is packed, and refreshed.json (incremental-refresh state) is left out.
from .get_index import FILES  # noqa: E402


def _derive(passphrase: str, salt: bytes) -> bytes:
    import hashlib

    return hashlib.scrypt(passphrase.encode("utf-8"), salt=salt, dklen=_KEYLEN,
                          n=_SCRYPT["n"], r=_SCRYPT["r"], p=_SCRYPT["p"],
                          maxmem=256 * 1024 * 1024)


def _aesgcm(key: bytes):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    return AESGCM(key)


def read_key(passphrase: str | None, key_file: str | None, *, confirm_new: bool = False) -> str:
    """A passphrase from --key, --key-file, the SHAULA_PACK_KEY environment variable, or a prompt."""
    if passphrase:
        return passphrase
    if key_file:
        return Path(key_file).expanduser().read_text(encoding="utf-8").strip()
    env = os.environ.get("SHAULA_PACK_KEY")
    if env:
        return env
    if not sys.stdin.isatty():
        raise ValueError("No key given. Pass --key, --key-file, or set SHAULA_PACK_KEY.")
    first = getpass.getpass("Passphrase: ")
    if confirm_new and first != getpass.getpass("Repeat passphrase: "):
        raise ValueError("The two passphrases do not match.")
    return first


def index_files(index_dir: Path) -> list[Path]:
    return sorted(p for p in Path(index_dir).iterdir() if p.is_file() and FILES.fullmatch(p.name))


def write_pack(index_dir, out, passphrase: str, *, level: int = 6, progress=None) -> Path:
    """Seal every index file under one key into `out`. Returns the path written."""
    index_dir, out = Path(index_dir), Path(out)
    files = index_files(index_dir)
    if not {"cli_meta.json", "cli_index.faiss"} <= {p.name for p in files}:
        raise ValueError(f"{index_dir} is not an index: cli_meta.json or cli_index.faiss is missing")
    salt = os.urandom(16)
    cipher = _aesgcm(_derive(passphrase, salt))
    header = {"v": 1, "kdf": {"name": "scrypt", **_SCRYPT},
              "files": [{"name": p.name, "size": p.stat().st_size} for p in files]}
    header_pt = json.dumps(header, separators=(",", ":")).encode("utf-8")
    header_nonce = os.urandom(12)
    header_ct = cipher.encrypt(header_nonce, header_pt, _HEADER_AAD)
    tmp = out.with_suffix(out.suffix + ".part")
    with open(tmp, "wb") as f:
        f.write(MAGIC)
        f.write(salt)
        f.write(header_nonce)
        f.write(struct.pack(">I", len(header_ct)))
        f.write(header_ct)
        for entry, path in zip(header["files"], files):
            if progress:
                progress(entry["name"], entry["size"])
            blob = zlib.compress(path.read_bytes(), level)
            nonce = os.urandom(12)
            ct = cipher.encrypt(nonce, blob, entry["name"].encode("utf-8"))
            f.write(nonce)
            f.write(struct.pack(">Q", len(ct)))
            f.write(ct)
    tmp.replace(out)
    return out


class _Reader:
    def __init__(self, path):
        self._f = open(path, "rb")

    def take(self, n):
        chunk = self._f.read(n)
        if len(chunk) != n:
            raise ValueError("The sealed file ends early; it is truncated or not a .spx file.")
        return chunk

    def close(self):
        self._f.close()


def open_pack(path, passphrase: str) -> dict[str, bytes]:
    """Decrypt a `.spx` into {file name: bytes}. Raises ValueError on a wrong key or a changed byte."""
    from cryptography.exceptions import InvalidTag

    reader = _Reader(Path(path))
    try:
        if reader.take(len(MAGIC)) != MAGIC:
            raise ValueError("Not a .spx file (bad magic).")
        salt = reader.take(16)
        cipher = _aesgcm(_derive(passphrase, salt))
        header_nonce = reader.take(12)
        (header_len,) = struct.unpack(">I", reader.take(4))
        try:
            header = json.loads(cipher.decrypt(header_nonce, reader.take(header_len), _HEADER_AAD))
        except InvalidTag:
            raise ValueError("Wrong key, or the file has been changed.") from None
        out = {}
        for entry in header["files"]:
            nonce = reader.take(12)
            (ct_len,) = struct.unpack(">Q", reader.take(8))
            try:
                blob = cipher.decrypt(nonce, reader.take(ct_len), entry["name"].encode("utf-8"))
            except InvalidTag:
                raise ValueError("Wrong key, or the file has been changed.") from None
            data = zlib.decompress(blob)
            if len(data) != entry["size"]:
                raise ValueError(f"{entry['name']} is the wrong size after decrypting.")
            out[entry["name"]] = data
        return out
    finally:
        reader.close()


def pack_manifest(path, passphrase: str) -> dict:
    """What a `.spx` holds, without keeping the decrypted bytes: {name: size} and the skill count."""
    sources = open_pack(path, passphrase)
    meta = json.loads(sources["cli_meta.json"])
    return {"skills": len(meta), "files": {name: len(data) for name, data in sources.items()}}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("index", nargs="?", help="the index folder to seal")
    parser.add_argument("out", nargs="?", help="the .spx file to write")
    parser.add_argument("--check", metavar="FILE.spx", help="open a sealed file and print what it holds")
    parser.add_argument("--key", help="the passphrase (prefer --key-file or SHAULA_PACK_KEY)")
    parser.add_argument("--key-file", help="a file whose first line is the passphrase")
    parser.add_argument("--level", type=int, default=6, help="zlib compression level 0-9 (default 6)")
    args = parser.parse_args()
    try:
        if args.check:
            manifest = pack_manifest(args.check, read_key(args.key, args.key_file))
            size = sum(manifest["files"].values())
            print(f"{args.check} opens: {manifest['skills']} skills, {len(manifest['files'])} files, "
                  f"{size / 1e6:.1f} MB when open")
            return
        if not args.index or not args.out:
            parser.error("give INDEX and OUT.spx, or --check FILE.spx")
        passphrase = read_key(args.key, args.key_file, confirm_new=True)
        written = write_pack(args.index, args.out, passphrase,
                             level=args.level, progress=lambda n, s: print(f"  sealing {n} ({s / 1e6:.1f} MB)", file=sys.stderr))
        print(f"{written}  {written.stat().st_size / 1e6:.1f} MB  (one encrypted file; keep the passphrase safe)")
    except (ValueError, OSError) as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
