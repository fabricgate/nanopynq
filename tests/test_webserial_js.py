"""The browser UARTBone client (sdk/js/transport/uartbone.js) puts the same bytes on the wire as the Python one."""

import json
from pathlib import Path

import pytest

from nanopynq.transport.uartbone import UARTBone
from tests.fakes import FakeUARTBoneDevice
from tests.jsrun import ROOT, node

JS = Path(__file__).parents[1] / "sdk" / "js" / "transport" / "uartbone.js"

_DRIVER = """
const { UARTBone } = require(process.argv[1]);
const sent = [];
const port = {
  resetInput() {},
  async write(b) { sent.push(...b); },
  async readExactly(n, timeoutMs) {
    if (process.argv[2] === "silent") throw new Error("timeout");
    return Uint8Array.from([0x4e, 0x50, 0x51, 0x31]);
  },
};
(async () => {
  const bone = new UARTBone(port);
  const out = {};
  // Not awaited one by one: the client itself must keep the transactions in order.
  const pending = [bone.read(0x1000), bone.write(0x2000, 0xdeadbeef), bone.read(0x0008)];
  out.results = (await Promise.allSettled(pending)).map((r) => (r.status === "fulfilled" ? r.value ?? null : "error"));
  out.sent = sent;
  try { await bone.read(0x1002); } catch (e) { out.unaligned = e.name; }
  console.log(JSON.stringify(out));
})();
"""


def _run(mode: str) -> dict:
    return json.loads(node(_DRIVER, str(JS), mode))


def test_js_client_matches_python_frames():
    dev = FakeUARTBoneDevice()
    ub = UARTBone(dev, 115200)
    ub.read(0x1000)
    ub.write(0x2000, 0xDEADBEEF)
    ub.read(0x0008)

    out = _run("answer")
    assert bytes(out["sent"]) == dev.received
    assert out["results"] == [0x4E505131, None, 0x4E505131]
    assert out["unaligned"] == "RangeError"


def test_js_client_keeps_going_after_a_timeout():
    out = _run("silent")
    assert out["results"] == ["error", None, "error"]
    assert len(out["sent"]) == 6 + 10 + 6


# ---------------------------------------------------------------- connect.js: board check

BASE_NPQ = json.loads(
    (ROOT / "src" / "nanopynq" / "data" / "designs" / "tangnano9k-base" / "base.npq").read_text(encoding="utf-8")
)
V10, V11 = 0x00010000, 0x00010001

_CHECK = """
const { UARTBone } = require("./sdk/js/transport/uartbone.js");
const npqConnect = require("./sdk/js/connect.js");
(async () => {
  const out = [];
  for (const { doc, regs, silent: quiet, wakes, noAnswer, fails } of JSON.parse(process.argv[1])) {
    let silent = quiet;
    const breaks = [];
    const sent = [];
    let rx = [];
    const port = {  // answers every read from regs (byte address -> value); unmapped reads give 0xdeadbeef
      resetInput() { rx = []; },
      async write(b) {
        sent.push(...b);
        if (b[0] !== 0x02 || silent) return;
        const v = regs[new DataView(b.buffer).getUint32(2) * 4] ?? 0xdeadbeef;
        rx = [v >>> 24, (v >>> 16) & 255, (v >>> 8) & 255, v & 255];
      },
      async readExactly(n) {
        if (rx.length < n) throw new Error(fails ?? "timeout");
        return Uint8Array.from(rx.splice(0, n));
      },
    };
    if (wakes !== undefined) port.sendBreak = async (ms) => { breaks.push(ms); silent = !wakes; };
    try {
      const t = performance.now();
      const ok = await npqConnect.checkBoard(doc, new UARTBone(port, 10), noAnswer);
      out.push({ ok, sent, breaks, ms: performance.now() - t });
    } catch (e) {
      out.push({ error: e.message, sent, breaks });
    }
  }
  console.log(JSON.stringify(out));
})();
"""


def _doc(sysinfo: str, did: str = "0xabf78d8c") -> dict:
    doc = json.loads(json.dumps(BASE_NPQ))
    doc["ips"]["sys"]["type"] = f"nanopynq:sysinfo:{sysinfo}"
    doc["design_id"] = did
    return doc


def _check(*scenarios: dict) -> list[dict]:
    out = json.loads(node(_CHECK, json.dumps(list(scenarios))))
    for r in out:  # what went on the wire, decoded by the Python fake device
        dev = FakeUARTBoneDevice()
        dev.write(bytes(r.pop("sent")))
        r["accesses"] = [(rw, a * 4) for rw, a in dev.accesses]
    return out


def _board(version: int, did: int | None = None) -> dict:
    regs = {0x0: 0x4E505131, 0x4: version}
    if did is not None:
        regs[0xC] = did
    return {str(k): v for k, v in regs.items()}


# (file sysinfo, board sys.version, board sys.design_id) -> connects, or the words the reason must contain
MATRIX = [
    ("1.1", V11, 0xABF78D8C, None),
    ("1.1", V11, 0x12345678, "another design: sys.design_id is 0x12345678"),
    ("1.1", V11, 0x0, "0x00000000 (built without a design ID)"),
    ("1.1", V10, None, "has no design ID, but the file declares nanopynq:sysinfo:1.1"),
    ("1.0", V10, None, "Rebuild the design, or use it from Python"),
    # spec 5.8: a 1.0 file is checked by the board's version alone
    ("1.0", V11, 0xABF78D8C, None),
    ("1.0", V11, 0x12345678, "another design"),
    ("1.0", V11, 0x0, "built without a design ID"),
]


@pytest.mark.parametrize(("file_v", "board_v", "board_id", "reason"), MATRIX)
def test_check_board_follows_spec_5_8_and_reads_only_sys(file_v, board_v, board_id, reason):
    (r,) = _check({"doc": _doc(file_v), "regs": _board(board_v, board_id)})
    if reason is None:
        assert r["ok"] == {"id": 0x4E505131, "version": board_v, "designId": board_id}
    else:
        assert reason in r["error"]
    reads = [0x0, 0x4] + ([0xC] if board_v >= V11 else [])
    assert r["accesses"] == [("r", a) for a in reads]  # sys only, and no write


def test_check_board_stops_after_sys_id():
    wrong, silent = _check(
        {"doc": _doc("1.1"), "regs": {"0": 0x12345678}}, {"doc": _doc("1.1"), "regs": {}, "silent": True}
    )
    assert "not a nanopynq design" in wrong["error"] and wrong["accesses"] == [("r", 0x0)]
    assert "No answer" in silent["error"] and silent["accesses"] == [("r", 0x0)]


def test_check_board_wakes_a_silent_port_with_one_break():
    board = _board(V11, 0xABF78D8C)
    woke, still, answering = _check(
        {"doc": _doc("1.1"), "regs": board, "silent": True, "wakes": True},
        {"doc": _doc("1.1"), "regs": board, "silent": True, "wakes": False},
        {"doc": _doc("1.1"), "regs": board, "wakes": True},
    )
    assert woke["ok"]["designId"] == 0xABF78D8C and woke["breaks"] == [250]
    assert woke["accesses"] == [("r", 0x0), ("r", 0x0), ("r", 0x4), ("r", 0xC)]
    assert "No answer" in still["error"] and still["breaks"] == [250] and still["accesses"] == [("r", 0x0)] * 2
    assert answering["breaks"] == []  # a port that answers gets none
    # the bridge gets its time to drop what the break left before the second request (timers may fire a little early)
    assert woke["ms"] >= 190


def test_check_board_sends_no_break_after_connect_time_or_for_another_failure():
    board = _board(V11, 0xABF78D8C)
    later, closed = _check(
        {"doc": _doc("1.1"), "regs": board, "silent": True, "wakes": True, "noAnswer": "the board stopped answering"},
        {"doc": _doc("1.1"), "regs": board, "silent": True, "wakes": True, "fails": "port closed"},
    )
    # a page's poll: other requests share the link, and one sent under a break would be lost
    assert later["error"] == "timeout. No answer: the board stopped answering." and later["breaks"] == []
    assert closed["error"].startswith("port closed.") and closed["breaks"] == []
    assert later["accesses"] == closed["accesses"] == [("r", 0x0)]


_HARDENING = """
const { frame } = require("./sdk/js/transport/uartbone.js");
const npqConnect = require("./sdk/js/connect.js");

(async () => {
  const out = {};

  // 1. uartbone frame() enforces 32-bit address bounds
  const badAddrs = [-4, 0x100000000, 0x100000004, 1.5, NaN, 2];
  out.frameBad = badAddrs.map((a) => { try { frame(2, a, 1); return "ok"; } catch (e) { return e.name; } });

  // 2. checkBoard() with a JtagBridge-like bone (no .port) does not throw TypeError on timeout
  const doc = JSON.parse(process.argv[1]);
  const jtagLikeBone = { async read() { throw new Error("timeout: no response"); } };
  out.jtagTimeoutErr = await npqConnect.checkBoard(doc, jtagLikeBone).then(() => "ok", (e) => `${e.name}: ${e.message}`);

  console.log(JSON.stringify(out));
})();
"""


def test_js_uartbone_and_connect_hardening():
    out = json.loads(node(_HARDENING, json.dumps(BASE_NPQ)))
    assert out["frameBad"] == ["RangeError"] * 6
    assert out["jtagTimeoutErr"].startswith("Error: timeout: no response. No answer:")
