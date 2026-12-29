"""Regression coverage for the ASAR 4.3.4 compatibility boundary."""
import hashlib
import json
import os
from pathlib import Path

import pytest

from pyasar import AsarFormatError, open_archive, pack
from pyasar import writer


def _archive(path, files, payload=b"data"):
    header = writer._string_pickle(json.dumps({"files": files}).encode())
    path.write_bytes(writer._pickle(len(header)) + header + payload)


def test_nested_links_preserve_final_link_and_header(tmp_path):
    archive = tmp_path / "app.asar"
    files = {
        "alias": {"link": "real"},
        "chain": {"link": "alias"},
        "real": {"files": {
            "inner": {"link": "target"},
        }},
        "target": {"files": {
            "file": {"size": 4, "offset": "0"},
            "last": {"link": "target/file"},
        }},
    }
    _archive(archive, files)
    opened = open_archive(archive)
    assert opened.read("chain/inner/file", verify=True) == b"data"
    assert opened.info("chain/inner/last") == {"link": "target/file"}
    with pytest.raises(OSError):
        opened.read("chain/inner/last")
    assert opened.read("chain/inner/last", follow_links=True) == b"data"
    assert opened.header == {"files": files}
    with pytest.raises(KeyError):
        opened.read("chain/inner/missing")
    assert opened.header == {"files": files}


@pytest.mark.parametrize("hops, accepted", [(40, True), (41, False)])
@pytest.mark.parametrize("directory", [False, True])
def test_link_depth_bound(tmp_path, hops, accepted, directory):
    archive = tmp_path / "app.asar"
    leaf = {"size": 4, "offset": "0"}
    files = {"real": {"files": {"file": leaf}} if directory else leaf}
    for i in range(hops):
        files[f"link{i}"] = {"link": f"link{i+1}" if i+1 < hops else "real"}
    _archive(archive, files)
    opened = open_archive(archive)
    name = "link0/file" if directory else "link0"
    if accepted:
        assert opened.read(name, follow_links=not directory) == b"data"
    else:
        with pytest.raises(AsarFormatError, match="too many"):
            opened.read(name, follow_links=not directory)
    assert opened.info("link0") == files["link0"]


@pytest.mark.parametrize("node", [
    {"size": 4, "offset": "0", "unpacked": "yes"},
    {"size": 4, "offset": "0", "executable": 1},
    {"size": 4, "unpacked": True, "offset": "-1"},
    {"size": 4, "unpacked": True, "executable": None},
    {"files": {}, "unpacked": 1},
    {"link": "target", "unpacked": "true"},
])
def test_open_rejects_invalid_flags_or_offset(tmp_path, node):
    archive = tmp_path / "app.asar"
    _archive(archive, {"entry": node})
    with pytest.raises(AsarFormatError):
        open_archive(archive)


INTEGRITY = {
    "algorithm": "SHA256", "hash": hashlib.sha256(b"data").hexdigest(),
    "blockSize": 4194304, "blocks": [hashlib.sha256(b"data").hexdigest()],
}


@pytest.mark.parametrize("field,value", [
    ("algorithm", None), ("hash", []), ("blockSize", 0),
    ("blockSize", True), ("blockSize", float("inf")), ("blockSize", float("nan")),
    ("blocks", {}), ("blocks", [1]),
])
@pytest.mark.parametrize("unpacked", [False, True])
def test_open_validates_integrity_shape(tmp_path, field, value, unpacked):
    archive = tmp_path / "app.asar"
    node = {"size": 4, "integrity": {**INTEGRITY, field: value}}
    node.update({"unpacked": True} if unpacked else {"offset": "0"})
    _archive(archive, {"entry": node})
    with pytest.raises(AsarFormatError, match="integrity"):
        open_archive(archive)


def test_optional_integrity_and_unknown_algorithm(tmp_path):
    path = tmp_path / "app.asar"
    _archive(path, {
        "legacy": {"size": 4, "offset": "0"},
        "known": {"size": 4, "offset": "0", "integrity": INTEGRITY},
        "unknown": {"size": 4, "offset": "0", "integrity": {**INTEGRITY, "algorithm": "other"}},
    })
    opened = open_archive(path)
    assert opened.read("legacy", verify=True) == b"data"
    assert opened.read("known", verify=True) == b"data"
    assert opened.read("unknown") == b"data"
    with pytest.raises(AsarFormatError, match="algorithm"):
        opened.read("unknown", verify=True)


def test_dedup_shares_only_packed_payload_and_preserves_metadata(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    for name in ("a.txt", "b.txt", "c.node", "d.node"):
        (source / name).write_bytes(b"duplicate")
    for name in ("empty1", "empty2"):
        (source / name).touch()
    (source / "other.txt").write_bytes(b"other")
    if os.name != "nt":
        (source / "b.txt").chmod(0o755)
    path = tmp_path / "app.asar"
    pack(source, path)
    opened = open_archive(path)
    assert opened.info("a.txt")["offset"] == opened.info("b.txt")["offset"]
    assert opened.info("empty1")["offset"] == opened.info("empty2")["offset"]
    assert path.stat().st_size - opened.base_offset == len(b"duplicateother")
    if os.name != "nt":
        assert "executable" not in opened.info("a.txt")
        assert opened.info("b.txt")["executable"] is True
    for name in opened.names():
        assert opened.read(name, verify=True) == (source / name).read_bytes()
    for name in ("c.node", "d.node"):
        sidecar = tmp_path / "app.asar.unpacked" / name
        assert sidecar.read_bytes() == b"duplicate"
        assert "offset" not in opened.info(name)


def test_dedup_rechecks_each_source(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    for name in ("a.txt", "b.txt"):
        (source / name).write_bytes(b"data")
    original = writer._integrity
    def mutate(path):
        result = original(path)
        if path.name == "b.txt":
            path.write_bytes(b"oops")
        return result
    monkeypatch.setattr(writer, "_integrity", mutate)
    with pytest.raises(ValueError, match="changed content"):
        pack(source, tmp_path / "app.asar")


def test_unpack_dir_propagates_preserving_leaf_callback_contract(tmp_path):
    source = tmp_path / "source"
    (source / "native/sub/empty").mkdir(parents=True)
    (source / "native/sub/run").write_bytes(b"run")
    (source / "outside.node").write_bytes(b"packed")
    calls = []
    def choose_leaf(path):
        calls.append(path.as_posix())
        return False
    path = tmp_path / "app.asar"
    pack(source, path, unpack=choose_leaf, unpack_dir=lambda p: p == Path("native"))
    opened = open_archive(path)
    native = opened.header["files"]["native"]
    assert native["unpacked"] is True
    assert native["files"]["sub"]["unpacked"] is True
    assert native["files"]["sub"]["files"]["empty"]["unpacked"] is True
    assert opened.info("native/sub/run")["unpacked"] is True
    assert "unpacked" not in opened.info("outside.node")
    assert sorted(calls) == ["native/sub/run", "outside.node"]
    assert (tmp_path / "app.asar.unpacked/native/sub/empty").is_dir()
    assert opened.read("native/sub/run", verify=True) == b"run"
