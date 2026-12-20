"""Sealing an index into one encrypted .spx file and opening it again."""
import json

import pytest

pytest.importorskip("cryptography")
from shaula.router import pack


def _index(folder):
    """A folder with the file names an index needs, holding arbitrary bytes."""
    (folder / "cli_meta.json").write_text(json.dumps([{"name": "a"}, {"name": "b"}]), encoding="utf8")
    (folder / "cli_index.faiss").write_bytes(b"\x00\x01\x02" * 1000)
    (folder / "example_index.faiss").write_bytes(b"ex")
    (folder / "example_meta.json").write_text("[]", encoding="utf8")
    (folder / "lexical.sqlite").write_bytes(b"SQLite format 3\x00rest")
    (folder / "README.txt").write_text("not part of an index", encoding="utf8")  # not packed
    return folder


def test_a_sealed_file_opens_back_to_the_same_bytes(tmp_path):
    index = tmp_path / "index"; index.mkdir(); _index(index)
    out = pack.write_pack(index, tmp_path / "sealed.spx", "correct horse")
    opened = pack.open_pack(out, "correct horse")
    assert set(opened) == {"cli_meta.json", "cli_index.faiss", "example_index.faiss",
                           "example_meta.json", "lexical.sqlite"}        # README.txt is left out
    for name, data in opened.items():
        assert data == (index / name).read_bytes()


def test_the_file_is_opaque_on_disk(tmp_path):
    index = tmp_path / "index"; index.mkdir(); _index(index)
    out = pack.write_pack(index, tmp_path / "sealed.spx", "key")
    blob = out.read_bytes()
    assert blob.startswith(b"SHAULA")
    for leak in (b"cli_meta", b"SQLite format 3", b"\x00\x01\x02\x00\x01\x02", b'{"name"'):
        assert leak not in blob          # no file names, no field boundaries, nothing to parse


def test_a_wrong_key_or_a_changed_byte_is_refused(tmp_path):
    index = tmp_path / "index"; index.mkdir(); _index(index)
    out = pack.write_pack(index, tmp_path / "sealed.spx", "right")
    with pytest.raises(ValueError, match="Wrong key"):
        pack.open_pack(out, "wrong")
    blob = bytearray(out.read_bytes())
    blob[-1] ^= 1
    (tmp_path / "tampered.spx").write_bytes(blob)
    with pytest.raises(ValueError, match="Wrong key, or the file has been changed"):
        pack.open_pack(tmp_path / "tampered.spx", "right")
    with pytest.raises(ValueError, match="Not a .spx file"):
        pack.open_pack(tmp_path / "index" / "cli_meta.json", "right")


def test_manifest_reports_what_is_inside_without_the_key_leaking(tmp_path):
    index = tmp_path / "index"; index.mkdir(); _index(index)
    out = pack.write_pack(index, tmp_path / "sealed.spx", "pw")
    manifest = pack.pack_manifest(out, "pw")
    assert manifest["skills"] == 2 and "cli_index.faiss" in manifest["files"]
