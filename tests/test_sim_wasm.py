"""`nanopynq build --sim` with its tools (YoWASP, Verilator and Emscripten on PATH), and the built .wasm opened
by sdk/js/sim.js in Node and driven through sdk/js/transport/uartbone.js, as a front end does."""

import json
import shutil
from pathlib import Path

import pytest

import nanopynq.build.design as bd
from nanopynq.build import sim
from nanopynq.npq import load_npq
from tests.jsrun import SDK, node

pytestmark = pytest.mark.simwasm
EXAMPLE = Path(__file__).resolve().parent / "data" / "pwm_9k"

# The host's clocks throw from the start: the simulation runs on the clocks it is given and nothing else.
_DRIVE = """
const boom = () => { throw new Error("the host's clock was read"); };
performance.now = boom;
Date.now = boom;
const s = require(process.argv[1]);
const { UARTBone } = require(process.argv[2]);
const bytes = require("fs").readFileSync(process.argv[3]);
(async () => {
  const log = [];
  const sim = await s.open(bytes, { log: (t) => log.push(t) });
  const port = {
    async write(b) { for (const v of b) if (!sim.push(v)) throw new Error("rx queue full"); },
    async readExactly(n) {
      const out = new Uint8Array(n);
      const limit = sim.cycles() + sim.clkHz;  // one simulated second
      for (let got = 0; got < n; ) {
        if (sim.cycles() >= limit) throw new Error(`timeout: ${got}/${n} bytes`);
        sim.tick(64);
        for (let b; got < n && (b = sim.pop()) >= 0; ) out[got++] = b;
      }
      return out;
    },
    resetInput() { sim.clearTx(); },
  };
  const bone = new UARTBone(port);
  const write = async (a, v) => { await bone.write(a, v); sim.tick(30000); };  // a write has no answer to wait for
  const out = { clkHz: sim.clkHz, leds: sim.leds, buttons: sim.buttons, memory: sim.memoryBytes() };
  const c0 = sim.cycles();
  out.design_id = (await bone.read(0xc)) >>> 0;
  out.cycles_per_read = sim.cycles() - c0;
  out.sys_id = (await bone.read(0x0)) >>> 0;
  out.buttons_idle = await bone.read(0x2000);
  sim.setButton(1, true);
  out.buttons_pressed = await bone.read(0x2000);
  out.leds_off = [0, 1, 2, 3, 4, 5].map((i) => sim.led(i));
  await write(0x1000, 0b00101);
  out.leds_on = [0, 1, 2, 3, 4, 5].map((i) => sim.led(i));
  await write(0x7004, 100);  // pwm: PERIOD
  await write(0x7008, 25);   // DUTY
  await write(0x7000, 1);    // CTRL: enable
  sim.duty(5); sim.duty(0); sim.duty(1);
  out.duty_at_once = [sim.duty(5) === (sim.led(5) ? 1 : 0), sim.duty(0), sim.duty(1)];  // no clocks in between
  sim.tick(100000);
  out.duty = [sim.duty(5), sim.duty(0), sim.duty(1)];
  out.bad = [];
  for (const f of [() => sim.led(6), () => sim.duty(-1), () => sim.setButton(2, true), () => sim.tick(-1)]) {
    try { f(); out.bad.push("no error"); } catch (e) { out.bad.push(e.name); }
  }
  sim.reset();
  out.after_reset = [sim.cycles(), sim.led(0), sim.pop(), (await bone.read(0x1000)) >>> 0];
  out.log = log;
  console.log(JSON.stringify(out));
})().catch((e) => { console.log(JSON.stringify({ crash: String(e) })); });
"""


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    missing = [*sim.missing_tools(), *([] if shutil.which("yowasp-yosys") else ["yowasp-yosys"])]
    if missing:
        pytest.skip(f"not on PATH: {', '.join(missing)}")
    design = tmp_path_factory.mktemp("sim") / "pwm"
    shutil.copytree(EXAMPLE, design, ignore=shutil.ignore_patterns("build", "dist"))
    return bd.build_design(design, sim=True)


def test_the_built_wasm_is_what_sim_js_opens(built):
    wasm = (built / "pwm.wasm").read_bytes()
    sim.check_wasm(wasm)
    _, exports = sim.wasm_interface(wasm)
    assert sorted(e for e in exports if e.startswith("sim_")) == sorted(sim.ABI_FUNCTIONS)
    # nothing of Verilator's is exported (THIRD_PARTY_NOTICES.md): the rest is Emscripten's start-up and stack
    rest = [e for e in exports if not e.startswith("sim_")]
    assert all("veril" not in e.lower() and not e.startswith(("_Z", "V")) for e in rest), rest
    assert all(e in ("memory", "_initialize", "__indirect_function_table", "setThrew") or "stack" in e for e in rest), (
        rest
    )
    assert len(wasm) < 1 << 20, len(wasm)  # 170 KB with Verilator 5.055 and Emscripten 7.0.3
    record = json.loads((built / "build.json").read_text())["simulation"]
    assert record["file"] == "pwm.wasm" and record["abi"] == 1 and all(record["tools"].values())


def test_an_included_file_next_to_its_source_is_found(built, tmp_path):
    design = tmp_path / "inc"
    shutil.copytree(EXAMPLE, design, ignore=shutil.ignore_patterns("build", "dist"))
    top = design / "top.v"
    (design / "defs.vh").write_text("`define LEDS 5\n")
    text = top.read_text()
    assert ".LED_WIDTH(5)" in text
    top.write_text('`include "defs.vh"\n' + text.replace(".LED_WIDTH(5)", ".LED_WIDTH(`LEDS)"))
    d = bd.load_config(design)
    ports = {
        "clk": ("input", 1),
        "uart_rx": ("input", 1),
        "uart_tx": ("output", 1),
        "led": ("output", 6),
        "btn": ("input", 2),
    }
    wasm = sim.build_sim([p for _, p in d.sources], ports, bd.get_board(d.board), design / "build" / "sim", "top", 1)
    sim.check_wasm(wasm.read_bytes())


def test_the_design_runs_and_answers_over_its_uart(built):
    npq = load_npq(built)
    out = json.loads(node(_DRIVE, str(SDK / "sim.js"), str(SDK / "transport" / "uartbone.js"), str(built / "pwm.wasm")))
    assert "crash" not in out, out
    assert (out["clkHz"], out["leds"], out["buttons"]) == (27_000_000, 6, 2)
    assert out["design_id"] == npq.design_id  # the wrapper gave the top the .npq's design_id
    assert out["sys_id"] == 0x4E505131
    assert 20_000 < out["cycles_per_read"] < 30_000  # 10 bytes of 10 bits at 234 clocks per bit, and the bus
    assert (out["buttons_idle"], out["buttons_pressed"]) == (0, 2)  # pressed = 1, whatever the board's level
    assert out["leds_off"] == [False] * 6 and out["leds_on"] == [True, False, True, False, False, False]
    assert out["duty_at_once"] == [True, 1, 0]  # no clocks since the last call: the level right now
    assert out["duty"][0] == pytest.approx(0.25, abs=0.001) and out["duty"][1:] == [1, 0]
    assert out["bad"] == ["RangeError"] * 4
    assert out["after_reset"] == [0, False, -1, 0]  # power-on again: the LED register is back at 0
    assert out["log"] == [] and out["memory"] >= 65536
