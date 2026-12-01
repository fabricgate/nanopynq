"""The WebUSB page (examples/webusb/index.html) loads a .fs with the family of the board it is for, as a host does
with bitstream.family of the .npq, so GowinSram.load makes that family's checks. Its own script runs in Node with
the real jtag.js and a stub DOM; GowinSram.load is replaced by one that records the family it gets."""

import json
from pathlib import Path

import pytest

from nanopynq.boards import get_board, list_boards, npq_family
from tests.jsrun import ROOT, node

JS = ROOT / "sdk" / "js" / "transport" / "jtag.js"
PAGE = ROOT / "examples" / "webusb" / "index.html"
DESIGNS = ROOT / "src" / "nanopynq" / "data" / "designs"

_DRIVER = """
const vm = require("vm"), fs = require("fs");
const inline = /<script>([\\s\\S]*?)<\\/script>/.exec(fs.readFileSync(process.argv[2], "utf8"))[1];
const RECORD = "GowinSram.prototype.load = async (text, onProgress, family) => { calls.push(family); return 0; };";
(async () => {
  const out = [];
  for (const path of JSON.parse(process.argv[3])) {
    const el = {};
    const ctx = vm.createContext({ console, performance, navigator: {}, calls: [],
      document: { getElementById: (id) => (el[id] ??= { textContent: "", value: 0 }) } });
    vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
    vm.runInContext(inline, ctx);
    vm.runInContext(RECORD, ctx);
    el.fs = { files: [{ name: "design.fs", text: async () => fs.readFileSync(path, "latin1") }] };
    await el.load.onclick();
    out.push({ calls: ctx.calls, log: el.log.textContent });
  }
  console.log(JSON.stringify(out));
})();
"""


def _load(*fs: Path) -> list[dict]:
    return json.loads(node(_DRIVER, str(JS), str(PAGE), json.dumps([str(p) for p in fs])))


def _fs(tmp_path: Path, header: str) -> Path:
    p = tmp_path / "design.fs"
    p.write_text(header + "10100101\n", encoding="ascii")
    return p


@pytest.mark.parametrize("board", [b for b in list_boards() if npq_family(get_board(b)) in ("gw1n", "gw2a")])
def test_the_page_loads_a_boards_fs_with_its_family(board):
    # the bundled .fs carries the silicon version nibble (the 9K's reads 0x1100481b), as the board does
    (out,) = _load(DESIGNS / f"{board}-base" / "base.fs")
    assert out["calls"] == [npq_family(get_board(board))] and "error" not in out["log"], out


def test_the_page_refuses_a_fs_for_another_board_before_loading():
    (out,) = _load(DESIGNS / "tangmega138kpro-base" / "base.fs")  # gw5a: this loader has no sequence for it
    assert out["calls"] == [] and "error: " in out["log"] and "0x" in out["log"], out


def test_the_page_refuses_a_fs_without_an_idcode_before_loading(tmp_path):
    (out,) = _load(_fs(tmp_path, ""))
    assert out["calls"] == [] and "error: " in out["log"], out


def test_the_page_looks_up_the_idcode_without_its_version_nibble(tmp_path):
    (out,) = _load(_fs(tmp_path, f"{0x06:08b}{0:024b}{0x0000081B | 0x1 << 28:032b}\n"))
    assert out["calls"] == ["gw2a"], out
