"""The browser JTAG code (sdk/js/transport/jtag.js) builds the same MPSSE bytes as src/nanopynq/transport/mpsse.py."""

import json
import random
from pathlib import Path

import pytest

from nanopynq.transport.jtagbridge import _command
from nanopynq.transport.mpsse import _resp_len, decode_shift, encode_shift
from tests.jsrun import node

JS = Path(__file__).parents[1] / "sdk" / "js" / "transport" / "jtag.js"

_DRIVER = """
const j = require(process.argv[1]);
const cases = JSON.parse(process.argv[2]);
console.log(JSON.stringify({
  enc: cases.enc.map(([v, n]) => j.encodeShift(BigInt(v), n)),
  dec: cases.dec.map(([r, n]) => j.decodeShift(r, n).toString()),
  tms: cases.tms.map((b) => j.tmsCmd(b)),
  cmd: cases.cmd.map(([a, w, d]) => j.command(a, w, d).toString()),
}));
"""


def test_js_shift_encoding_matches_python():
    rnd = random.Random(1)
    widths = [1, 2, 7, 8, 9, 16, 32, 33, 63, 64, 65, 200]
    enc = [(rnd.getrandbits(n), n) for n in widths for _ in range(3)]
    dec = [(list(rnd.randbytes(_resp_len(n))), n) for n in widths for _ in range(3)]
    tms = ["1", "10", "100", "01100", "11111"]
    cmd = [(0x0, False, 0), (0x1000, True, 0xDEADBEEF), (0xFFFFFFFC, False, 0), (0x800000, True, 1)]
    cases = {"enc": [[str(v), n] for v, n in enc], "dec": dec, "tms": tms, "cmd": cmd}
    out = json.loads(node(_DRIVER, str(JS), json.dumps(cases)))
    assert [bytes(b) for b in out["enc"]] == [encode_shift(v, n) for v, n in enc]
    assert [int(x) for x in out["dec"]] == [decode_shift(bytes(r), n) for r, n in dec]
    # mpsse.Mpsse.tms: [0x4B, len - 1, bits LSB first]
    assert out["tms"] == [[0x4B, len(b) - 1, sum(int(c) << i for i, c in enumerate(b))] for b in tms]
    assert [int(x) for x in out["cmd"]] == [_command(a, w, d) for a, w, d in cmd]


_PARSE = """
const j = require(process.argv[1]);
const fs = require("fs"), crypto = require("crypto");
const { data, idcode } = j.parseFs(fs.readFileSync(process.argv[2], "latin1"));
console.log(JSON.stringify({ sha: crypto.createHash("sha256").update(data).digest("hex"), n: data.length, idcode,
                             rev: [0x01, 0x80, 0x0f, 0xa5].map((b) => j.REV[b]) }));
"""


def test_js_reads_a_fs_like_the_fpga_wants_it():
    # The bytes sent to XFER_WRITE: every non-comment line, 8 characters per byte, first character = MSB
    # (openFPGALoader's FsParser up to its first empty line). Checked on the 20K (reports/report_webusb.md).
    import hashlib

    fs = Path(__file__).parents[1] / "src" / "nanopynq" / "data" / "designs" / "tangnano20k-base" / "base.fs"
    lines = [ln.strip() for ln in fs.read_text(encoding="ascii").splitlines()]
    want = b"".join(int(ln, 2).to_bytes(len(ln) // 8, "big") for ln in lines if ln and not ln.startswith("//"))
    out = json.loads(node(_PARSE, str(JS), str(fs)))
    assert (out["sha"], out["n"]) == (hashlib.sha256(want).hexdigest(), len(want))
    assert out["idcode"] == 0x0000081B
    assert out["rev"] == [0x80, 0x01, 0xF0, 0xA5]


# A fake debugger: runs the MPSSE opcodes jtag.js sends through a TAP state machine and records the TDI bits
# clocked while in Shift-DR (and any data bits clocked outside a shift state).
_TAP = """
const j = require(process.argv[1]);
const NEXT = { TLR: ["RTI", "TLR"], RTI: ["RTI", "SDS"], SDS: ["CDR", "SIS"], CDR: ["SDR", "E1D"], SDR: ["SDR", "E1D"],
  E1D: ["PDR", "UDR"], PDR: ["PDR", "E2D"], E2D: ["SDR", "UDR"], UDR: ["RTI", "SDS"], SIS: ["CIR", "TLR"],
  CIR: ["SIR", "E1I"], SIR: ["SIR", "E1I"], E1I: ["PIR", "UIR"], PIR: ["PIR", "E2I"], E2I: ["SIR", "UIR"], UIR: ["RTI", "SDS"] };
function fakeUsb(pkt, failReads = 0) {
  const t = { state: "RTI", dr: [], stray: 0, purges: 0, answer: [], failReads };
  const clk = (tms, tdi) => {
    if (t.state === "SDR") t.dr.push(tdi); else if (tdi !== undefined && t.state !== "SIR") t.stray++;
    t.state = NEXT[t.state][tms];
  };
  t.usb = {
    async controlTransferOut(setup) { if (setup.request === 0 && setup.value === 1) { t.purges++; t.answer = []; } },
    async transferOut(ep, b) {
      for (let i = 0; i < b.length;) {
        const op = b[i];
        if (op === 0x39) { const n = b[i + 1] | (b[i + 2] << 8); for (let k = 0; k <= n; k++) { for (let q = 0; q < 8; q++) clk(0, (b[i + 3 + k] >> q) & 1); t.answer.push(0); } i += 4 + n; }
        else if (op === 0x3b) { for (let q = 0; q <= b[i + 1]; q++) clk(0, (b[i + 2] >> q) & 1); t.answer.push(0); i += 3; }
        else if (op === 0x4b || op === 0x6b) { for (let q = 0; q <= b[i + 1]; q++) clk((b[i + 2] >> q) & 1, op === 0x6b ? (b[i + 2] >> 7) & 1 : undefined); if (op === 0x6b) t.answer.push(0); i += 3; }
        else if (op === 0x87) i++;
        else throw new Error("unexpected opcode 0x" + op.toString(16));
      }
      return { status: "ok", bytesWritten: b.length };
    },
    async transferIn(ep, n) {
      if (t.failReads > 0) { t.failReads--; throw new Error("stall"); }
      const out = [];
      while (t.answer.length && out.length + 2 < n) { out.push(1, 0x60); out.push(...t.answer.splice(0, pkt - 2)); }
      if (!out.length) out.push(1, 0x60);
      const u = Uint8Array.from(out);
      return { status: "ok", data: new DataView(u.buffer) };
    },
  };
  return t;
}
(async () => {
  const out = { dr: [], stale: null };
  for (const pkt of [64, 512]) for (const len of [1, 2, 4095, 4096, 4097, 8193]) {
    const t = fakeUsb(pkt);
    const data = Uint8Array.from({ length: len }, (_, i) => (i * 37 + 11) & 0xff);
    await new j.GowinSram(new j.Mpsse(t.usb, pkt))._dr(data);
    const want = [];
    for (const b of data) for (let q = 7; q >= 0; q--) want.push((b >> q) & 1);
    out.dr.push({ pkt, len, same: t.dr.length === want.length && t.dr.every((x, i) => x === want[i]), state: t.state, stray: t.stray });
  }
  const t = fakeUsb(512, 1);
  const m = new j.Mpsse(t.usb, 512);
  m.shift(0x42, 8);
  let failed = false;
  try { await m.flush(); } catch (e) { failed = true; }
  m.shift(0x42, 8);
  const [v] = await m.flush();
  out.stale = { failed, purges: t.purges, value: Number(v) };
  console.log(JSON.stringify(out));
})();
"""


def test_js_sends_the_whole_bitstream_inside_shift_dr():
    # The prototype once wrote the data while the move to Shift-DR was still queued (reports/report_webusb.md 3).
    out = json.loads(node(_TAP, str(JS)))
    assert out["dr"] and all(r["same"] and r["state"] == "RTI" and r["stray"] == 0 for r in out["dr"]), out["dr"]
    # a failed flush leaves its answer behind: the next flush purges the receive buffer first (as mpsse.py)
    assert out["stale"] == {"failed": True, "purges": 1, "value": 0}


# GowinSram.load by family (bitstream.family of the .npq), as load_sram in src/nanopynq/gowin.py. The fake debugger
# answers 0 to every read, so the board's IDCODE is 0; status() is replaced by the value under test.
_FAMILY = """
const j = require(process.argv[1]);
const cases = JSON.parse(process.argv[2]);
const usb = {
  async controlTransferOut() {},
  async transferOut(ep, b) { return { status: "ok", bytesWritten: b.length }; },
  async transferIn() { return { status: "ok", data: new DataView(Uint8Array.from([1, 0x60, 0, 0, 0, 0, 0]).buffer) }; },
};
const bits = (n, w) => n.toString(2).padStart(w, "0");
(async () => {
  const out = [];
  for (const c of cases) {
    const sram = new j.GowinSram(new j.Mpsse(usb, 512));
    const cmds = [];
    sram.status = async () => c.status;
    sram.cmd = async (x) => { cmds.push(x); };
    sram.poll = async () => { throw new Error("erase started"); };
    const fs = (c.idcode === undefined ? "" : bits(0x06, 8) + bits(0, 24) + bits(c.idcode, 32) + "\\n") + bits(0xa5, 8) + "\\n";
    try { await sram.load(fs, undefined, c.family); out.push({ name: "none" }); }
    catch (e) { out.push({ name: e.name, message: e.message, cmds }); }
  }
  console.log(JSON.stringify(out));
})();
"""
READY_9K, NOT_READY_9K, READY_20K, CRC = 0x0003F020, 0x00021020, 0x00006020, 1 << 0
ERASING = {"name": "Error", "message": "erase started", "cmds": [0x15]}  # CONFIG_ENABLE: the checks let it through


def _load(**case):
    (out,) = json.loads(node(_FAMILY, str(JS), json.dumps([case])))
    return out


def test_js_refuses_a_gw1n_that_is_not_ready_before_erasing():
    out = _load(family="gw1n", status=NOT_READY_9K)
    assert out["name"] == "GowinNotReady" and out["cmds"] == [] and "0x21020" in out["message"]
    assert _load(family="gw1n", status=READY_9K) == ERASING


@pytest.mark.parametrize("bit", [16, 15, 12], ids=["POR", "READY", "VLD"])
def test_js_refuses_a_gw1n_with_any_one_of_por_ready_vld_clear(bit):
    out = _load(family="gw1n", status=READY_9K & ~(1 << bit))
    assert out["name"] == "GowinNotReady" and out["cmds"] == [], out


def test_js_names_the_not_ready_gw1n_before_its_wrong_idcode():
    # a GW1N in that state reports its sibling's IDCODE: the power cycle is the fix, not another board
    assert _load(family="gw1n", status=NOT_READY_9K, idcode=0x0100481B)["name"] == "GowinNotReady"
    out = _load(family="gw1n", status=READY_9K, idcode=0x0100481B)
    assert out["name"] == "Error" and "IDCODE 0x100481b" in out["message"] and out["cmds"] == []


def test_js_checks_the_crc_error_on_a_gw2a_only():
    assert "CRC error" in _load(family="gw2a", status=READY_20K | CRC)["message"]
    assert _load(family="gw2a", status=READY_20K) == ERASING  # no POR / READY / VLD on a GW2A: not a GW1N's check
    assert _load(family="gw1n", status=READY_9K | CRC) == ERASING


def test_js_refuses_a_family_it_has_no_sequence_for():
    for family in ("gw5a", "gw9z", ""):
        out = _load(family=family, status=READY_20K)
        assert out["name"] == "GowinUnsupportedFamily" and out["cmds"] == [], family


def test_js_without_a_family_loads_as_before():
    """A nanopynq-design/1 file has no family: no readiness check, the CRC check for any device."""
    assert _load(status=NOT_READY_9K) == ERASING
    assert "CRC error" in _load(status=READY_9K | CRC)["message"]


_HARDENING = """
const j = require(process.argv[1]);
(async () => {
  const out = {};

  // 1. Mpsse._read() and _drain() time out on a stalled transferIn and check status/data
  const hangingUsb = { transferIn: () => new Promise(() => {}) };
  const mHang = new j.Mpsse(hangingUsb, 64, 40);
  out.readTimeout = await mHang._read(1).then(() => "ok", (e) => e.message);
  out.drainTimeout = await mHang._drain().then(() => "ok", (e) => e.message);

  const stallUsb = { transferIn: async () => ({ status: "stall", data: null }) };
  const mStall = new j.Mpsse(stallUsb, 64, 100);
  out.readStall = await mStall._read(1).then(() => "ok", (e) => `${e.name}: ${e.message}`);
  out.drainStall = await mStall._drain().then(() => "ok", (e) => `${e.name}: ${e.message}`);

  // 2. Mpsse.open() cleans up interface/device on setup failure and waits >= 40 ms settle delay on success
  const failLog = [];
  const failUsb = {
    configuration: { interfaces: [{ alternate: { endpoints: [{ direction: "in", packetSize: 64 }] } }] },
    async open() { failLog.push("open"); },
    async claimInterface(i) { failLog.push("claim:" + i); },
    async controlTransferOut() { throw new Error("ctrl failed"); },
    async releaseInterface(i) { failLog.push("release:" + i); },
    async close() { failLog.push("close"); },
  };
  out.openErr = await j.Mpsse.open(failUsb).then(() => "ok", (e) => e.message);
  out.openCleanup = failLog;

  let ctrlDoneAt = 0, drainAt = 0;
  const okUsb = {
    configuration: { interfaces: [{ alternate: { endpoints: [{ direction: "in", packetSize: 512 }] } }] },
    async open() {},
    async claimInterface() {},
    async controlTransferOut() { ctrlDoneAt = Date.now(); },
    async transferIn() {
      if (!drainAt) drainAt = Date.now();
      return { status: "ok", data: new DataView(Uint8Array.from([1, 0x60]).buffer) };
    },
    async transferOut(ep, b) { return { status: "ok", bytesWritten: b.length }; },
  };
  await j.Mpsse.open(okUsb);
  out.settleMs = drainAt - ctrlDoneAt;

  // 3. parseFs() parity with gowin.py: trims, skips blank lines, requires // for comments, rejects empty
  const parsed = j.parseFs("\\n  // comment\\n\\n  10100101  \\n\\n00001111\\n");
  out.parseBytes = [...parsed.data];
  out.parseEmpty = (() => { try { j.parseFs("\\n// only comments\\n"); return "ok"; } catch (e) { return e.message; } })();
  out.parseSingleSlash = (() => { try { j.parseFs("/ not a comment\\n10100101\\n"); return "ok"; } catch (e) { return e.message; } })();

  // GowinSram.load() rejects empty .fs before touching the FPGA
  const erased = [];
  const sramEmpty = new j.GowinSram(new j.Mpsse(okUsb, 512));
  sramEmpty.cmd = async (c) => { erased.push(c); };
  out.loadEmptyErr = await sramEmpty.load("\\n// empty\\n").then(() => "ok", (e) => e.message);
  out.loadEmptyCmds = erased;

  // GowinSram._dr() marks m._stale = true on failure
  let writes = 0;
  const drFailUsb = {
    async transferOut(ep, b) {
      writes++;
      if (writes >= 2) throw new Error("usb dropped");
      return { status: "ok", bytesWritten: b.length };
    },
    async transferIn() { return { status: "ok", data: new DataView(Uint8Array.from([1, 0x60]).buffer) }; },
  };
  const mDr = new j.Mpsse(drFailUsb, 64, 100);
  out.drErr = await new j.GowinSram(mDr)._dr(Uint8Array.from([1, 2, 3])).then(() => "ok", (e) => e.message);
  out.drStale = mDr._stale;

  // 4. 32-bit address bounds in command() and JtagBridge
  const bridge = new j.JtagBridge(new j.Mpsse(okUsb, 512));
  const badAddrs = [-4, 0x100000000, 0x100000004, 1.5, NaN, 2];
  out.cmdBad = badAddrs.map((a) => { try { j.command(a); return "ok"; } catch (e) { return e.name; } });
  out.readBad = await Promise.all(badAddrs.map((a) => bridge.read(a).then(() => "ok", (e) => e.name)));
  out.writeBad = await Promise.all(badAddrs.map((a) => bridge.write(a, 0).then(() => "ok", (e) => e.name)));

  console.log(JSON.stringify(out));
})();
"""


def test_js_jtag_hardening():
    out = json.loads(node(_HARDENING, str(JS)))
    assert "timeout" in out["readTimeout"] and "timeout" in out["drainTimeout"]
    assert out["readStall"] == "Error: USB read: stall" and out["drainStall"] == "Error: USB read: stall"
    assert out["openErr"] == "ctrl failed"
    assert out["openCleanup"] == ["open", "claim:0", "release:0", "close"]
    assert out["settleMs"] >= 40
    assert out["parseBytes"] == [0xA5, 0x0F]
    assert "no bitstream lines" in out["parseEmpty"]
    assert "not a .fs file" in out["parseSingleSlash"]
    assert "no bitstream lines" in out["loadEmptyErr"] and out["loadEmptyCmds"] == []
    assert out["drErr"] == "usb dropped" and out["drStale"] is True
    assert out["cmdBad"] == ["RangeError"] * 6
    assert out["readBad"] == ["RangeError"] * 6
    assert out["writeBad"] == ["RangeError"] * 6


_EXTRA = """
const j = require(process.argv[1]);
(async () => {
  const reads = [];
  let next = null; // what the debugger sends after the next write: 2 status bytes, then the answer
  const usb = {
    async controlTransferOut() {},
    async transferOut(ep, b) { if (next) { reads.push(next); next = null; } return { status: "ok", bytesWritten: b.length }; },
    async transferIn() { return { status: "ok", data: new DataView(Uint8Array.from(reads.shift() || [1, 0x60]).buffer) }; },
  };
  const m = new j.Mpsse(usb, 512, 100);
  const flush = (answer) => {
    next = [1, 0x60, ...answer];
    m.shift(0, 8);
    return m.flush().then((v) => Number(v[0]), (e) => e.message);
  };
  const out = {};
  out.extra = await flush([0x0a << 1, 0, 0xfa, 0x3b]); // the answer plus a "bad command" report
  out.stale = m._stale;
  out.exact = await flush([0x0b << 1, 0]);
  console.log(JSON.stringify(out));
})();
"""


def test_js_more_bytes_than_asked_for_is_an_error_not_dropped():
    # as mpsse.py: extra bytes mean the answers are out of step (a late one, or 0xFA "bad command")
    out = json.loads(node(_EXTRA, str(JS)))
    assert "out of step" in str(out["extra"]) and out["stale"] is True
    assert out["exact"] == 0x0B
