// Opens a simulation .wasm built by `nanopynq build --sim` (the ABI of docs/spec_sim_abi.md, version 1).
// The .wasm is the publisher's code. All it can reach is what this file hands it: the imports below. It gets no
// wall clock (clock_time_get answers in simulated time), no file, no network. A .wasm that asks for any other
// import is refused before it runs.
// Classic script (global `nanopynqSim`): importScripts() in a Worker, require() in Node.
"use strict";

// The only imports a simulation .wasm may have; the same list as IMPORTS in src/nanopynq/build/sim.py.
const IMPORTS = {
  wasi_snapshot_preview1: [
    "proc_exit", "clock_time_get", "fd_close", "fd_write", "fd_read",
    "environ_sizes_get", "environ_get", "fd_seek", "fd_fdstat_get",
  ],
  env: ["__syscall_dup3"],
};
const EXPORTS = [
  "memory", "_initialize", "sim_abi_version", "sim_clk_hz", "sim_pin_count", "sim_init", "sim_tick",
  "sim_uart_rx_push", "sim_uart_tx_pop", "sim_uart_tx_clear", "sim_set_pin", "sim_get_pin", "sim_pin_duty",
  "sim_cycles",
];
const ABI = 1;
const MAX_PINS = 32;
const LOG_LIMIT = 65536; // bytes of stdout and stderr handed to `log` over the simulation's life; the rest is dropped

const EBADF = 8;
const ENOSYS = 52;

// The import object. `state` is { memory, clkHz, ticked, logged }: the loader's own count of the clocks it has
// run, so that answering the clock never calls back into the .wasm.
function imports(state, log) {
  const dv = () => new DataView(state.memory.buffer);
  const text = new TextDecoder();
  const wasi = {
    proc_exit: (code) => {
      throw new Error(`the simulation exited (${code})`);
    },
    // Simulated time, never the host's: a wall clock inside the .wasm would be a timer for side channels.
    clock_time_get: (_id, _precision, out) => {
      const ns = state.clkHz > 0 ? Math.floor((state.ticked / state.clkHz) * 1e9) : 0;
      dv().setBigUint64(out, BigInt(ns), true);
      return 0;
    },
    fd_write: (fd, iovs, n, nwritten) => {
      let total = 0;
      let s = "";
      for (let k = 0; k < n; k++) {
        const p = dv().getUint32(iovs + 8 * k, true);
        const l = dv().getUint32(iovs + 8 * k + 4, true);
        const take = Math.min(l, LOG_LIMIT - state.logged);
        if (take > 0 && (fd === 1 || fd === 2)) {
          s += text.decode(new Uint8Array(state.memory.buffer, p, take));
          state.logged += take;
        }
        total += l;
      }
      if (s) log(s);
      dv().setUint32(nwritten, total >>> 0, true);
      return 0;
    },
    environ_sizes_get: (count, size) => {
      dv().setUint32(count, 0, true);
      dv().setUint32(size, 0, true);
      return 0;
    },
    environ_get: () => 0,
    fd_close: () => EBADF,
    fd_read: () => EBADF,
    fd_seek: () => EBADF,
    fd_fdstat_get: () => EBADF,
  };
  return { wasi_snapshot_preview1: wasi, env: { __syscall_dup3: () => -ENOSYS } };
}

function index(i, count, what) {
  if (!Number.isInteger(i) || i < 0 || i >= count) throw new RangeError(`${what} ${i} is not 0..${count - 1}`);
  return i;
}

// The simulation in `bytes` (an ArrayBuffer or a typed array), powered on. `log(text)` gets what the .wasm
// prints. Rejects a .wasm with an import outside IMPORTS, without the ABI's exports, or of another ABI version.
async function open(bytes, { log = () => {} } = {}) {
  const module = await WebAssembly.compile(bytes);
  for (const i of WebAssembly.Module.imports(module)) {
    if (i.kind !== "function" || !Object.hasOwn(IMPORTS, i.module) || !IMPORTS[i.module].includes(i.name)) {
      throw new Error(`refused: the .wasm imports ${i.module}.${i.name} (${i.kind})`);
    }
  }
  const exported = new Map(WebAssembly.Module.exports(module).map((e) => [e.name, e.kind]));
  for (const e of EXPORTS) {
    if (exported.get(e) !== (e === "memory" ? "memory" : "function")) {
      throw new Error(`refused: the .wasm has no export ${e}`);
    }
  }
  const state = { memory: null, clkHz: 0, ticked: 0, logged: 0 };
  // The memory is an export, so it is not there while the start function runs; the ABI's .wasm has none.
  const x = (await WebAssembly.instantiate(module, imports(state, log))).exports;
  state.memory = x.memory;
  x._initialize();
  if (x.sim_abi_version() !== ABI) throw new Error(`refused: simulation ABI ${x.sim_abi_version()}, not ${ABI}`);
  x.sim_init();
  const clkHz = x.sim_clk_hz();
  const leds = x.sim_pin_count(0);
  const buttons = x.sim_pin_count(1);
  if (!(Number.isFinite(clkHz) && clkHz > 0)) throw new Error(`refused: sim_clk_hz is ${clkHz}`);
  for (const [what, n] of [["LED", leds], ["button", buttons]]) {
    if (!Number.isInteger(n) || n < 0 || n > MAX_PINS) throw new Error(`refused: ${n} ${what}s`);
  }
  state.clkHz = clkHz;
  return {
    clkHz, // the clock the design runs at, in Hz: simulated seconds = cycles() / clkHz
    leds, // how many LEDs: led(i) and duty(i) take 0..leds-1
    buttons, // how many buttons: setButton(i, pressed) takes 0..buttons-1
    // Run n clocks (0 .. 2^32-1).
    tick(n) {
      if (!Number.isInteger(n) || n < 0 || n > 0xffffffff) throw new RangeError(`tick: ${n} clocks`);
      state.ticked += n;
      x.sim_tick(n);
    },
    cycles: () => x.sim_cycles(), // clocks since power-on
    // A byte the board receives on its UART; false when the queue (4096 bytes) is full.
    push: (byte) => x.sim_uart_rx_push(byte & 0xff) === 0,
    pop: () => x.sim_uart_tx_pop(), // the next byte the board sent, or -1
    clearTx: () => x.sim_uart_tx_clear(),
    setButton: (i, pressed) => x.sim_set_pin(index(i, buttons, "button"), pressed ? 1 : 0),
    led: (i) => x.sim_get_pin(index(i, leds, "LED")) === 1, // lit right now
    // The share of clocks LED i was lit since the last duty(i) (0..1), then that count starts again: one
    // reader per LED.
    duty: (i) => x.sim_pin_duty(index(i, leds, "LED")),
    memoryBytes: () => state.memory.buffer.byteLength, // for the host's limit on what the .wasm may grow to
    // Power-on again: a new design, empty queues, cycles() = 0.
    reset() {
      x.sim_init();
      state.ticked = 0;
    },
  };
}

const nanopynqSim = { open, imports, IMPORTS, EXPORTS, ABI, LOG_LIMIT };
if (typeof module !== "undefined") module.exports = nanopynqSim;
