# The simulation ABI (version 1)

`nanopynq build --sim` turns a design into `dist/<name>.wasm` next to its `.fs` and `.npq`: a simulation of the
same Verilog, for trying a design without a board. A host opens it with `sdk/js/sim.js` and talks to it the way
it talks to a board, with UARTBone over the design's own UART.

This file is the contract between the harness (`src/nanopynq/data/sim/harness.cpp`, compiled into every `.wasm`),
the loader (`sdk/js/sim.js`) and the build's own check (`src/nanopynq/build/sim.py`). The three change together,
in one pull request.

## What is simulated

- The design's own top, unchanged, at the board's clock (`boards.yaml` `clock_hz`). A written wrapper gives it
  the `DESIGN_ID` of the `.npq` and connects `clk`, `uart_rx`, `uart_tx`, `led` and `btn`. Other inputs are held
  at 0, other outputs are left open.
- Pins are logical: a lit LED reads 1 and a pressed button is 1, whatever level the board uses
  (`boards.yaml` `led_active_low`, `btn_active_low`). Pin `i` is bit `i` of the top's `led` or `btn`.
- Only designs with a UART link (`clk`, `uart_rx`, `uart_tx` on the top). Vendor primitives (PLLs, serializers,
  block RAM instantiated by name) have no model: a design that needs one builds without `--sim`.
- The `design_id` a host reads from the simulation is the one the build wrote into the wrapper. That it matches
  the `.npq` shows the two come from the same build, not that the circuit is right.

## The module

One WebAssembly module (Emscripten `STANDALONE_WASM`, no JavaScript glue), single-threaded.

### Imports

The module may import these functions and nothing else. The loader refuses a module with any other import, or
with an import of these names that is not a function, before running it; the build fails on one.

| Module | Name | What the loader gives |
|---|---|---|
| `wasi_snapshot_preview1` | `clock_time_get` | Simulated time: the clocks run so far divided by the clock frequency, in ns. Never the host's clock |
| `wasi_snapshot_preview1` | `fd_write` | Text written to stdout or stderr goes to the host's `log`, up to 65536 bytes over the simulation's life; the rest is dropped. Other file descriptors are dropped |
| `wasi_snapshot_preview1` | `proc_exit` | Throws: the simulation has ended |
| `wasi_snapshot_preview1` | `environ_sizes_get`, `environ_get` | An empty environment |
| `wasi_snapshot_preview1` | `fd_close`, `fd_read`, `fd_seek`, `fd_fdstat_get` | `EBADF` |
| `env` | `__syscall_dup3` | `-ENOSYS` |

### Exports

`memory`, `_initialize` (called once, before anything else) and:

```c
int    sim_abi_version(void);        // 1
double sim_clk_hz(void);             // the clock, in Hz
int    sim_pin_count(int kind);      // kind 0: LEDs, 1: buttons; any other kind: 0
void   sim_init(void);               // power-on
void   sim_tick(uint32_t n);         // run n clocks
int    sim_uart_rx_push(int byte);   // a byte for the board's uart_rx: 0, or -1 when the queue is full
int    sim_uart_tx_pop(void);        // the next byte the board sent on uart_tx, or -1
void   sim_uart_tx_clear(void);      // drop the bytes not yet popped
void   sim_set_pin(int idx, int v);  // button idx: 1 = pressed
int    sim_get_pin(int idx);         // LED idx: 1 = lit, right now
double sim_pin_duty(int idx);        // LED idx: the share of clocks it was lit, 0.0 .. 1.0
double sim_cycles(void);             // clocks since sim_init
```

- **`sim_init`** makes a new design, as after configuration: registers at their initial values, both UART
  queues empty, every button released, `sim_cycles` 0, every duty interval started. It may be called again.
  Before the first `sim_init`, `sim_tick` and `sim_set_pin` do nothing.
- **UART.** The harness does the bit timing (8N1 at the board's baud rate, `round(clock / baud)` clocks per bit).
  The queue towards the board holds 4096 bytes. The queue from the board holds 4096 bytes too; a byte that
  arrives when it is full is lost, and so is one whose stop bit is 0.
- **Pins.** `sim_set_pin` takes effect at the next clock. With `idx` outside `0 .. sim_pin_count(kind) - 1`,
  `sim_set_pin` does nothing, `sim_get_pin` returns 0 and `sim_pin_duty` returns 0.0. There are at most 32 LEDs
  and 32 buttons. Pins have no names in version 1.
- **`sim_pin_duty(idx)`** is how a host shows a PWM-dimmed LED, which `sim_get_pin` at one instant cannot.
  - Each LED has its own interval: from the last `sim_pin_duty` call for that `idx` (the first time, from
    `sim_init`) to now.
  - It returns the clocks the LED was lit in the interval divided by the clocks in the interval. Then that
    LED's interval starts again.
  - When the interval holds no clocks (two calls with no `sim_tick` between them, or right after `sim_init`), it
    returns the level right now: 1.0 if lit, 0.0 if not. It never returns NaN.
  - Calling it starts the interval again, so each LED has one reader.

## Time

The `.wasm` has no clock of its own. Time passes only in `sim_tick`, and `clock_time_get` answers from the clocks
run so far. A host that wants the design to run in real time calls `sim_tick` from a timer.

A host that runs a `.wasm` it did not build should keep it that way, because a fine-grained wall clock inside
untrusted code is a tool for timing side channels:

- give `sim_tick` a fixed number of clocks per timer callback, not a number computed from a measured duration;
- feed UART bytes and button changes in at those callbacks only.

`sdk/js/sim.js` does not run the timer; that loop, and the limits on CPU time and memory (`memoryBytes()`), are
the host's. Run the simulation in a Worker, so that the page can stop it.

## Versions

- The loader refuses a module whose `sim_abi_version` it does not know.
- A change to the meaning of an export, or a new import, is a new version. Published designs keep their `.wasm`,
  so a loader keeps opening the older versions it supports.

## Tested tools

Verilator 5.055 and Emscripten 7.0.3 (CI builds and runs a simulation with them). Other versions may add
imports; the build then fails instead of writing a `.wasm` the loader would refuse. `build.json` records the
versions used, the `.wasm`'s sha256 and the ABI version under `simulation`.
