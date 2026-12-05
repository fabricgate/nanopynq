"""sdk/js/sim.js without a built simulation, in Node: what it refuses, and what its imports hand the .wasm.
tests/test_sim_wasm.py opens a real one."""

import base64
import json

from nanopynq.build import sim
from tests.jsrun import SDK, node
from tests.test_sim import FUNC, wasm

_LISTS = """
const s = require(process.argv[1]);
console.log(JSON.stringify({ imports: s.IMPORTS, exports: s.EXPORTS, abi: s.ABI }));
"""

_REFUSE = """
const s = require(process.argv[1]);
const cases = JSON.parse(process.argv[2]);
(async () => {
  const out = [];
  for (const b64 of cases) {
    out.push(await s.open(Buffer.from(b64, "base64")).then(() => "opened", (e) => e.message));
  }
  console.log(JSON.stringify(out));
})();
"""

# The imports are called as the .wasm would call them, on a memory the test holds. The host's clocks throw: an
# answer that used one would not come back.
_IMPORTS = """
const s = require(process.argv[1]);
const boom = () => { throw new Error("the host's clock was read"); };
performance.now = boom;
Date.now = boom;
globalThis.Date = class { constructor() { boom(); } static now() { boom(); } };
const memory = new WebAssembly.Memory({ initial: 4 });
const dv = new DataView(memory.buffer);
const state = { memory, clkHz: 0, ticked: 0, logged: 0 };
const logged = [];
const im = s.imports(state, (t) => logged.push(t));
const wasi = im.wasi_snapshot_preview1;
const out = {};
const clock = () => { wasi.clock_time_get(0, 0n, 64); return dv.getBigUint64(64, true).toString(); };
out.before_init = clock();
state.clkHz = 27000000; state.ticked = 40500000;
out.after_ticks = clock();
// fd_write: two iovecs of "ab" and "c" to stdout, one to a file descriptor nobody has
new Uint8Array(memory.buffer).set(Buffer.from("abc"), 200);
dv.setUint32(100, 200, true); dv.setUint32(104, 2, true); dv.setUint32(108, 202, true); dv.setUint32(112, 1, true);
out.rc = wasi.fd_write(1, 100, 2, 300);
out.nwritten = dv.getUint32(300, true);
wasi.fd_write(7, 100, 2, 300);
out.logged = logged.slice();
// the log stops at LOG_LIMIT bytes; the .wasm is still told its bytes were written
dv.setUint32(100, 1024, true); dv.setUint32(104, 100000, true);
state.logged = 0; logged.length = 0;
wasi.fd_write(2, 100, 1, 300); wasi.fd_write(2, 100, 1, 300);
out.capped = [logged.length, logged[0].length, state.logged, dv.getUint32(300, true), s.LOG_LIMIT];
out.files = [wasi.fd_read(0, 0, 0, 0), wasi.fd_close(1), wasi.fd_seek(1, 0n, 0, 0), wasi.fd_fdstat_get(1, 0)];
out.dup = im.env.__syscall_dup3(1, 2, 0);
try { wasi.proc_exit(3); } catch (e) { out.exit = e.message; }
out.names = [Object.keys(wasi).sort(), Object.keys(im.env)];
console.log(JSON.stringify(out));
"""


def test_python_and_javascript_allow_the_same_imports_and_ask_for_the_same_exports():
    js = json.loads(node(_LISTS, str(SDK / "sim.js")))
    assert js == {"imports": sim.IMPORTS, "exports": sim.EXPORTS, "abi": sim.ABI}


def test_a_wasm_outside_the_abi_is_refused_before_it_runs():
    allowed = [(m, n, FUNC) for m, names in sim.IMPORTS.items() for n in names]
    cases = [
        wasm([*allowed, ("env", "emscripten_notify_memory_growth", FUNC)], sim.EXPORTS),
        wasm([("wasi_snapshot_preview1", "fd_open", FUNC)], sim.EXPORTS),
        wasm([("toString", "call", FUNC)], sim.EXPORTS),  # a name every JavaScript object has
        wasm([("env", "__syscall_dup3", b"\x02\0\x01")], sim.EXPORTS),  # an allowed name, but a memory
        wasm(allowed, [e for e in sim.EXPORTS if e != "sim_pin_duty"]),
    ]
    out = json.loads(node(_REFUSE, str(SDK / "sim.js"), json.dumps([base64.b64encode(c).decode() for c in cases])))
    assert out == [
        "refused: the .wasm imports env.emscripten_notify_memory_growth (function)",
        "refused: the .wasm imports wasi_snapshot_preview1.fd_open (function)",
        "refused: the .wasm imports toString.call (function)",
        "refused: the .wasm imports env.__syscall_dup3 (memory)",
        "refused: the .wasm has no export sim_pin_duty",
    ]


def test_the_imports_hand_over_simulated_time_and_a_bounded_log_only():
    out = json.loads(node(_IMPORTS, str(SDK / "sim.js")))
    assert out["before_init"] == "0"
    assert out["after_ticks"] == "1500000000"  # 40.5 M clocks at 27 MHz = 1.5 s, in ns
    assert (out["rc"], out["nwritten"], out["logged"]) == (0, 3, ["abc"])
    assert out["capped"] == [1, 65536, 65536, 100000, 65536]
    assert out["files"] == [8, 8, 8, 8] and out["dup"] == -52
    assert out["exit"] == "the simulation exited (3)"
    assert out["names"] == [sorted(sim.IMPORTS["wasi_snapshot_preview1"]), sim.IMPORTS["env"]]
