"""tools/fetch_oss.py with synthetic tarballs over file:// URLs (no network)."""

import hashlib
import io
import json
import os
import re
import shlex
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import fetch_oss as fo  # noqa: E402

RELEASE = "2026-11-30"
SUITE = {
    "oss-cad-suite/bin/yosys": b"#!/bin/sh\n",
    "oss-cad-suite/lib/libfoo.so.1": b"lib",
    "oss-cad-suite/lib/python3.11/site-packages/apycula/__init__.py": b"# apycula\n",
    "oss-cad-suite/lib/python3.11/site-packages/apycula/gowin_pack.py": b"# pack\n",
    "oss-cad-suite/lib/python3.11/site-packages/yaml/__init__.py": b"# not for OVL\n",
    "oss-cad-suite/share/nextpnr/himbaechel/gowin/chipdb-GW1NS-4.bin": b"chipdb",
}


def make_tgz(path: Path, files: dict[str, bytes], links: dict[str, str] | None = None) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(path, "w:gz") as tar:
        for name, data in files.items():
            ti = tarfile.TarInfo(name)
            ti.size, ti.mode = len(data), 0o755 if "/bin/" in name else 0o644
            tar.addfile(ti, io.BytesIO(data))
        for name, target in (links or {}).items():
            ti = tarfile.TarInfo(name)
            ti.type, ti.linkname = tarfile.SYMTYPE, target
            tar.addfile(ti)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def use_pins(monkeypatch, tmp_path: Path, url: str, sha256: str | None) -> None:
    pins = {
        "releases": {RELEASE: {"url": url, "sha256": sha256}},
        "boards": {"tangnano4k": {"release": RELEASE, "chipdb": "share/nextpnr/himbaechel/gowin/chipdb-GW1NS-4.bin"}},
    }
    (tmp_path / "pins.json").write_text(json.dumps(pins))
    monkeypatch.setattr(fo, "PINS", tmp_path / "pins.json")


def env_lines(out: str) -> dict[str, str]:
    return dict(shlex.split(line)[0].split("=", 1) for line in out.splitlines())


@pytest.fixture
def suite(tmp_path, monkeypatch) -> Path:
    tgz = tmp_path / "src" / "oss-cad-suite-linux-x64-20261130.tgz"
    sha = make_tgz(tgz, SUITE, {"oss-cad-suite/lib/libfoo.so": "libfoo.so.1"})
    use_pins(monkeypatch, tmp_path, tgz.as_uri(), sha)
    return tgz


def test_fetch_checks_unpacks_and_gives_oss_ovl_chipdb(tmp_path, suite, capsys):
    cache = tmp_path / "cache"
    fo.main(["--board", "tangnano4k", "--cache-dir", str(cache)])
    env = env_lines(capsys.readouterr().out)
    oss, ovl = cache / f"oss-cad-suite-{RELEASE}", cache / f"ovl-{RELEASE}"
    assert env == {
        "OSS": str(oss),
        "OVL": str(ovl),
        "CHIPDB": str(oss / "share/nextpnr/himbaechel/gowin/chipdb-GW1NS-4.bin"),
    }
    assert sorted(p.name for p in cache.iterdir()) == [oss.name, ovl.name]  # no tarball or temp folder left
    assert [p.name for p in ovl.iterdir()] == ["apycula"]
    assert sorted(p.name for p in (ovl / "apycula").iterdir()) == ["__init__.py", "gowin_pack.py"]
    assert os.access(oss / "bin/yosys", os.X_OK)
    assert (oss / "lib/libfoo.so").is_symlink() and (oss / "lib/libfoo.so").read_bytes() == b"lib"


def test_cached_release_is_used_without_downloading(tmp_path, suite, capsys):
    cache = tmp_path / "cache"
    fo.main(["--board", "tangnano4k", "--cache-dir", str(cache)])
    first = env_lines(capsys.readouterr().out)
    suite.unlink()  # the source is gone: a second download would fail
    fo.main(["--board", "tangnano4k", "--cache-dir", str(cache), "--json"])
    assert json.loads(capsys.readouterr().out) == first
    fo.main(["--release", RELEASE, "--cache-dir", str(cache)])  # as the CI Sim job: no board, no CHIPDB
    assert env_lines(capsys.readouterr().out) == {"OSS": first["OSS"], "OVL": first["OVL"]}


def test_sha256_mismatch_stops_before_unpacking(tmp_path, suite, monkeypatch):
    use_pins(monkeypatch, tmp_path, suite.as_uri(), "0" * 64)
    monkeypatch.setattr(fo, "unpack", lambda *a: pytest.fail("unpacked a tarball whose sha256 does not match"))
    cache = tmp_path / "cache"
    with pytest.raises(SystemExit, match="sha256 mismatch"):
        fo.main(["--board", "tangnano4k", "--cache-dir", str(cache)])
    assert list(cache.iterdir()) == []


def test_release_without_a_pinned_sha256_is_refused_before_downloading(tmp_path, monkeypatch):
    use_pins(monkeypatch, tmp_path, "https://example.invalid/oss.tgz", None)
    monkeypatch.setattr(fo.urllib.request, "urlopen", lambda *a, **k: pytest.fail("downloaded"))
    with pytest.raises(SystemExit, match="no sha256 is pinned"):
        fo.main(["--board", "tangnano4k", "--cache-dir", str(tmp_path / "cache")])
    assert not (tmp_path / "cache").exists()


@pytest.mark.parametrize(
    "files, links",
    [
        ({"../../../evil": b"x"}, None),  # from the temporary unpack folder up to tmp_path
        ({}, {"oss-cad-suite/evil": "/etc/passwd"}),
        ({}, {"oss-cad-suite/evil": "../../../../evil"}),
    ],
)
def test_member_outside_the_folder_refuses_the_whole_archive(tmp_path, monkeypatch, files, links):
    tgz = tmp_path / "src" / "oss.tgz"
    sha = make_tgz(tgz, {**SUITE, **files}, links)  # good members first: none may be written either
    use_pins(monkeypatch, tmp_path, tgz.as_uri(), sha)
    monkeypatch.setattr(tarfile.TarFile, "extractall", lambda *a, **k: pytest.fail("extracted before refusing"))
    cache = tmp_path / "cache"
    with pytest.raises(SystemExit, match="refusing"):
        fo.main(["--board", "tangnano4k", "--cache-dir", str(cache)])
    assert list(cache.iterdir()) == [] and not (tmp_path / "evil").exists()


def test_run_builds_with_the_variables_set(tmp_path, suite, monkeypatch):
    calls = []
    run = lambda cmd, env: calls.append((cmd, env)) or SimpleNamespace(returncode=0)  # noqa: E731
    monkeypatch.setattr(fo.subprocess, "run", run)
    with pytest.raises(SystemExit) as e:
        fo.main(["--board", "tangnano4k", "--cache-dir", str(tmp_path / "cache"), "--run", "--design", "camera"])
    assert e.value.code == 0
    (cmd, env), oss = calls[0], tmp_path / "cache" / f"oss-cad-suite-{RELEASE}"
    assert cmd[1:] == [str(ROOT / "tools/build_base.py"), "--board", "tangnano4k", "--design", "camera"]
    assert (env["OSS"], env["OVL"]) == (str(oss), str(tmp_path / "cache" / f"ovl-{RELEASE}"))
    assert env["CHIPDB"] == str(oss / "share/nextpnr/himbaechel/gowin/chipdb-GW1NS-4.bin")


def test_pins_match_the_bundled_designs_and_ci():
    pins = json.loads(fo.PINS.read_text(encoding="utf-8"))
    for release, pin in pins["releases"].items():
        date = release.replace("-", "")
        assert pin["url"] == (
            f"https://github.com/YosysHQ/oss-cad-suite-build/releases/download/{release}/"
            f"oss-cad-suite-linux-x64-{date}.tgz"
        )
        assert pin["sha256"] is None or re.fullmatch("[0-9a-f]{64}", pin["sha256"])
    designs = ROOT / "src" / "nanopynq" / "data" / "designs"
    for board, b in pins["boards"].items():  # each board: the release and chipdb its bundled designs record
        tools = [json.loads(p.read_text())["tools"] for p in designs.glob(f"{board}-*/build.json")]
        assert tools, board
        want = (b["release"].replace("-", ""), Path(b["chipdb"]).name)
        assert {(t["oss_cad_suite"], t["chipdb"]["file"]) for t in tools} == {want}, board
    ci = re.findall(r"fetch_oss\.py --release (\S+)", (ROOT / ".github/workflows/ci.yaml").read_text())
    assert ci and all(pins["releases"][r]["sha256"] for r in ci)  # CI only fetches what it can check
