"""Optional integration test against an installed official @electron/asar."""

import json
import os
import subprocess
from pathlib import Path

import pytest

from pyasar import open_archive, pack


@pytest.mark.skipif(
    not os.environ.get("PYASAR_OFFICIAL_MODULE"),
    reason="set PYASAR_OFFICIAL_MODULE to @electron/asar/lib/asar.js",
)
def test_official_bidirectional_interoperability(tmp_path):
    source = tmp_path / "source"
    (source / "empty-dir").mkdir(parents=True)
    contents = {
        "empty.txt": b"",
        "exact.bin": b"x" * (4 * 1024 * 1024),
        "tail.bin": b"y" * (4 * 1024 * 1024 + 1),
        "native.node": b"native",
        "duplicate-a.txt": b"same content",
        "duplicate-b.txt": b"same content",
        "unicode-中文.txt": b"utf8 filename",
    }
    for name, data in contents.items():
        (source / name).write_bytes(data)
    ours = tmp_path / "ours.asar"
    official = tmp_path / "official.asar"
    pack(source, ours)
    script = """
import { pathToFileURL } from 'node:url';
import fs from 'node:fs';
import path from 'node:path';
import assert from 'node:assert/strict';
const [modulePath, source, ours, official] = process.argv.slice(1);
const asar = await import(pathToFileURL(modulePath));
await asar.createPackageWithOptions(source, official, { unpack: '*.node' });
const metadata = {};
for (const name of fs.readdirSync(source)) {
  if (!fs.statSync(path.join(source, name)).isFile()) continue;
  assert.deepEqual(asar.extractFile(ours, name), fs.readFileSync(path.join(source, name)));
  metadata[name] = asar.statFile(official, name);
}
asar.extractAll(ours, path.join(path.dirname(ours), 'official-out'));
console.log(JSON.stringify(metadata));
"""
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script,
         str(Path(os.environ["PYASAR_OFFICIAL_MODULE"]).resolve()),
         str(source), str(ours), str(official)],
        check=True, capture_output=True, text=True, encoding="utf-8",
    )
    metadata = json.loads(result.stdout)
    opened = open_archive(official)
    opened.extract(tmp_path / "python-out", verify=True)
    for name, data in contents.items():
        assert opened.read(name, verify=True) == data
        assert open_archive(ours).info(name)["integrity"] == metadata[name]["integrity"]
        assert (tmp_path / "official-out" / name).read_bytes() == data
        assert (tmp_path / "python-out" / name).read_bytes() == data
    for archive in (open_archive(ours), opened):
        assert archive.info("duplicate-a.txt")["offset"] == archive.info("duplicate-b.txt")["offset"]
    assert (tmp_path / "official-out" / "empty-dir").is_dir()
    assert (tmp_path / "python-out" / "empty-dir").is_dir()


def _official(script, *args):
    return subprocess.run(
        ["node", "--input-type=module", "-e", script,
         str(Path(os.environ["PYASAR_OFFICIAL_MODULE"]).resolve()),
         *(str(arg) for arg in args)],
        check=True, capture_output=True, text=True, encoding="utf-8",
    )


@pytest.mark.skipif(not os.environ.get("PYASAR_OFFICIAL_MODULE"),
                    reason="requires official asar")
@pytest.mark.skipif(os.name == "nt", reason="requires POSIX symlink creation")
def test_official_directory_link_chain(tmp_path):
    source = tmp_path / "source"
    (source / "real/sub").mkdir(parents=True)
    (source / "real/sub/main.js").write_bytes(b"hello")
    (source / "alias").symlink_to("real", target_is_directory=True)
    (source / "chain").symlink_to("alias", target_is_directory=True)
    (source / "nested").symlink_to("chain/sub", target_is_directory=True)
    (source / "real/sub/final.js").symlink_to("main.js")
    ours = tmp_path / "ours.asar"
    official = tmp_path / "official.asar"
    pack(source, ours)
    _official("""
import {pathToFileURL} from 'node:url';
import assert from 'node:assert/strict';
const [modulePath, source, ours, official] = process.argv.slice(1);
const asar = await import(pathToFileURL(modulePath));
await asar.createPackage(source, official);
for (const archive of [ours, official]) {
  for (const name of ['alias/sub/main.js', 'chain/sub/main.js', 'nested/main.js']) {
    assert.equal(asar.extractFile(archive, name, false).toString(), 'hello');
    assert.equal(asar.statFile(archive, name, false).size, 5);
  }
  assert.equal(typeof asar.statFile(archive, 'chain/sub/final.js', false).link, 'string');
  assert.equal(asar.extractFile(archive, 'chain/sub/final.js', true).toString(), 'hello');
}
""", source, ours, official)
    for archive in (ours, official):
        opened = open_archive(archive)
        for name in ("alias/sub/main.js", "chain/sub/main.js", "nested/main.js"):
            assert opened.read(name, verify=True) == b"hello"
        assert "link" in opened.info("chain/sub/final.js")
        assert opened.read("chain/sub/final.js", follow_links=True, verify=True) == b"hello"


@pytest.mark.skipif(not os.environ.get("PYASAR_OFFICIAL_MODULE"),
                    reason="requires official asar")
def test_official_unpack_dir_and_executable(tmp_path):
    source = tmp_path / "source"
    (source / "native/sub").mkdir(parents=True)
    (source / "native/sub/run").write_bytes(b"hello")
    (source / "other").write_bytes(b"other")
    if os.name != "nt":
        (source / "native/sub/run").chmod(0o755)
    ours = tmp_path / "ours.asar"
    official = tmp_path / "official.asar"
    pack(source, ours, unpack_dir=lambda p: p == Path("native"))
    _official("""
import {pathToFileURL} from 'node:url';
import assert from 'node:assert/strict';
import path from 'node:path';
const [modulePath, source, ours, official] = process.argv.slice(1);
const asar = await import(pathToFileURL(modulePath));
await asar.createPackageWithOptions(source, official, {unpackDir: 'native'});
for (const archive of [ours, official]) {
  assert.equal(asar.statFile(archive, 'native').unpacked, true);
  assert.equal(asar.statFile(archive, path.join('native', 'sub')).unpacked, true);
  assert.equal(asar.statFile(archive, path.join('native', 'sub', 'run')).unpacked, true);
  if (process.platform !== 'win32') {
    assert.equal(asar.statFile(archive, path.join('native', 'sub', 'run')).executable, true);
  }
  assert.equal(asar.extractFile(archive, path.join('native', 'sub', 'run')).toString(), 'hello');
  assert.equal(asar.extractFile(archive, 'other').toString(), 'other');
}
""", source, ours, official)
    for archive in (ours, official):
        opened = open_archive(archive)
        assert opened.header["files"]["native"]["unpacked"] is True
        assert opened.read("native/sub/run", verify=True) == b"hello"
        assert opened.read("other", verify=True) == b"other"
        if os.name != "nt":
            assert opened.info("native/sub/run")["executable"] is True
