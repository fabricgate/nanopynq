"""Fetch the oss-cad-suite pinned in tools/oss_pins.json and give OSS, OVL and CHIPDB for tools/build_base.py.

Usage: uv run python tools/fetch_oss.py --board tangnano4k|tangnano20k [--release DATE] [--cache-dir DIR] [--json]
       uv run python tools/fetch_oss.py --board tangnano4k --run [--design camera] [--seed N] [--out DIR]
       python3 tools/fetch_oss.py --release DATE    (OSS and OVL only, as the CI Sim job uses it)

- tools/oss_pins.json: per release the Linux x64 tarball and its sha256; per board the release its bundled designs
  were built with (build.json "oss_cad_suite") and its chipdb inside the suite. Linux x64 only.
- The tarball is checked against the pinned sha256 before anything is unpacked; a release with no sha256 pinned is
  refused before downloading. Members that would land outside the folder (absolute, .., links out, devices) are
  refused before any is extracted.
- Cache: $XDG_CACHE_HOME/nanopynq/oss-cad-suite (~/.cache/nanopynq/oss-cad-suite), or --cache-dir. A release
  unpacks to oss-cad-suite-<release>/ and is reused from there without downloading. Folders appear by a rename only
  when complete, so an interrupted run leaves nothing that looks cached.
- OVL is ovl-<release>/ holding a copy of the suite's own lib/python*/site-packages/apycula and nothing else, so
  PYTHONPATH=OVL adds only Apicula, the same one the suite's chipdb was generated from.
- Prints OSS=..., OVL=..., CHIPDB=... (shell-quoted; CHIPDB only with --board) on stdout, progress on stderr.
  --run runs tools/build_base.py --board BOARD with them set, the remaining arguments and this Python (so: uv run).
- Standard library only: the CI Sim job runs it before uv sync.
"""

import argparse
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from collections.abc import Callable
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
PINS = TOOLS / "oss_pins.json"


def default_cache() -> Path:
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "nanopynq" / "oss-cad-suite"


def _publish(dst: Path, fill: Callable[[Path], Path]) -> Path:
    """Make dst from what fill(tmp) returns, built in a temporary folder next to dst and renamed only on success.
    shortcut: two runs filling the same empty cache at once both download and the second fails at the rename."""
    tmp = Path(tempfile.mkdtemp(prefix=f".{dst.name}-", dir=dst.parent))
    try:
        fill(tmp).rename(dst)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return dst


def unpack(tgz: Path, dest: Path) -> None:
    """Extract tgz into dest, refusing the whole archive if any member would land outside dest."""
    with tarfile.open(tgz) as tar:
        members = tar.getmembers()
        try:
            for m in members:  # all checked before the first is written
                tarfile.data_filter(m, str(dest))
        except tarfile.FilterError as e:
            sys.exit(f"refusing {tgz.name}: {e}")
        tar.extractall(dest, members=members, filter="data")


def fetch_suite(release: str, pin: dict, cache: Path) -> Path:
    """The unpacked suite of release, downloaded and checked against pin["sha256"] unless already in cache."""
    oss = cache / f"oss-cad-suite-{release}"
    if oss.is_dir():
        print(f"oss-cad-suite {release}: cached in {oss}", file=sys.stderr)
        return oss

    def fill(tmp: Path) -> Path:
        tgz = tmp / pin["url"].rsplit("/", 1)[-1]
        print(f"downloading {pin['url']}", file=sys.stderr)
        with urllib.request.urlopen(pin["url"]) as r, tgz.open("wb") as f:
            shutil.copyfileobj(r, f, 1 << 20)
        with tgz.open("rb") as f:
            got = hashlib.file_digest(f, "sha256").hexdigest()
        if got != pin["sha256"]:
            sys.exit(f"sha256 mismatch for {tgz.name}: got {got}, pinned {pin['sha256']}; not unpacked")
        unpack(tgz, tmp / "x")
        if not (tmp / "x" / "oss-cad-suite").is_dir():
            sys.exit(f"{tgz.name} has no oss-cad-suite/ folder")
        return tmp / "x" / "oss-cad-suite"

    return _publish(oss, fill)


def make_ovl(release: str, oss: Path, cache: Path) -> Path:
    """ovl-<release>/apycula: a copy of the suite's own Apicula package and nothing else."""
    ovl = cache / f"ovl-{release}"
    if ovl.is_dir():
        return ovl
    found = sorted(oss.glob("lib/python*/site-packages/apycula"))
    if len(found) != 1:
        sys.exit(f"expected one lib/python*/site-packages/apycula in {oss}, found {[str(p) for p in found]}")

    def fill(tmp: Path) -> Path:
        shutil.copytree(found[0], tmp / "apycula")
        return tmp

    return _publish(ovl, fill)


def main(argv: list[str] | None = None) -> None:
    pins = json.loads(PINS.read_text(encoding="utf-8"))
    ap = argparse.ArgumentParser()
    ap.add_argument("--board", choices=sorted(pins["boards"]))
    ap.add_argument("--release", choices=sorted(pins["releases"]), help="default: the one --board is pinned to")
    ap.add_argument("--cache-dir", type=Path, default=default_cache())
    ap.add_argument("--json", action="store_true", help="print the variables as a JSON object")
    ap.add_argument("--run", action="store_true", help="run tools/build_base.py --board BOARD [remaining arguments]")
    args, rest = ap.parse_known_args(argv)
    if rest and not args.run:
        ap.error(f"unrecognized arguments: {' '.join(rest)}")
    if not (args.board or args.release) or (args.run and not args.board):
        ap.error("give --board (--release alone only without --run)")
    board = pins["boards"].get(args.board, {})
    release = args.release or board["release"]
    pin = pins["releases"][release]
    if not pin["sha256"]:
        pinned = ", ".join(r for r, p in pins["releases"].items() if p["sha256"])
        sys.exit(
            f"no sha256 is pinned for oss-cad-suite {release} in {PINS.name}, so it is not downloaded; add it from a "
            f"checked download, or pick a pinned release with --release ({pinned})"
        )

    cache = args.cache_dir.resolve()
    cache.mkdir(parents=True, exist_ok=True)
    oss = fetch_suite(release, pin, cache)
    env = {"OSS": str(oss), "OVL": str(make_ovl(release, oss, cache))}
    if board:
        chipdb = oss / board["chipdb"]
        if not chipdb.is_file():
            sys.exit(f"{board['chipdb']} is not in {oss}")
        env["CHIPDB"] = str(chipdb)
    if args.run:
        cmd = [sys.executable, str(TOOLS / "build_base.py"), "--board", args.board, *rest]
        sys.exit(subprocess.run(cmd, env=os.environ | env).returncode)
    print(json.dumps(env) if args.json else "\n".join(f"{k}={shlex.quote(v)}" for k, v in env.items()))


if __name__ == "__main__":
    main()
