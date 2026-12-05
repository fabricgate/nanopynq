# nanopynq JavaScript

The JavaScript that reads `.npq` files and talks to a board, for front ends that do not run Python and want the same
checks (a registry's board page, a desktop app). It is not part of the Python package.

| File | What it is | Mirrors |
|---|---|---|
| `npq.js` | Reads a `.npq`: the checks V1-V11, the design_id and the description of each IP (global `npq`) | `src/nanopynq/npq.py` |
| `connect.js` | The serial settings from a file, and the check that the board runs its design (global `npqConnect`) | the sysinfo check in `src/nanopynq/overlay.py` |
| `transport/uartbone.js` | LiteX UARTBone client over any port with `write`, `readExactly` and `resetInput` (global `UARTBone`) | `src/nanopynq/transport/uartbone.py` |
| `sim.js` | Opens a simulation `.wasm` built by `nanopynq build --sim`, with a fixed set of imports and no wall clock (global `nanopynqSim`) | `src/nanopynq/data/sim/harness.cpp`, `src/nanopynq/build/sim.py` (the ABI: `docs/spec_sim_abi.md`) |
| `transport/jtag.js` | JTAG over the onboard debugger with WebUSB, the JTAG bridge and SRAM loading | `src/nanopynq/transport/mpsse.py`, `jtagbridge.py`, `src/nanopynq/gowin.py` |

Only `transport/jtag.js` (a WebUSB device) touches a browser API, and it does not call `navigator.usb`: the page
chooses the device and hands it over. The rest runs anywhere JavaScript does. Drawing controls from a `.npq` and
handling a Web Serial port are the front end's own: it gives `uartbone.js` its port in the shape above (with
`sendBreak(ms)` as well, `npqConnect.checkBoard` wakes a silent UART with one break at connect time). A front end
without WebUSB keeps `jtag.js` and hands it an object shaped like a WebUSB `USBDevice` (below).

## The IP description

`npq.description(name, ip)` turns an IP of a document `readNpq` accepted into the description Python gives
(`_description` in `src/nanopynq/npq.py`, the shape of `Overlay.ip_dict`), so a front end that draws controls reads
the file the way Python does:

```js
const doc = await npq.readNpq(bytes);
const ips = Object.fromEntries(Object.entries(doc.ips).map(([n, ip]) => [n, npq.description(n, ip)]));
```

- `phys_addr`, `addr_range` (`0x1000` when the file has none) and each register's `offset` are numbers.
- A register has `read_effect` only when it is `true`. The host reads such registers, and `wo` ones, only when the
  user asks (spec 5.3).
- A register's `doc` and `fields`, a field's `doc` and the IP's `doc` are there only when the file has them. A field
  without its own `access` gets its register's.
- `parameters` and `streams` are copied as they are, except that `-0` becomes `0` as in Python.

`tests/test_npq_js.py` compares it with Python's on every shared input that passes.

## A simulation instead of a board

`nanopynqSim.open(bytes)` opens the `.wasm` that `nanopynq build --sim` wrote next to a design's `.npq`. It runs
the design's own Verilog, so a front end reads and writes its registers with `uartbone.js`, as on a board:

```js
const sim = await nanopynqSim.open(wasmBytes, { log: (text) => console.log(text) });
const port = {
  async write(bytes) { for (const b of bytes) if (!sim.push(b)) throw new Error("rx queue full"); },
  async readExactly(n) { /* sim.tick(...) until sim.pop() has given n bytes, or a limit in sim.cycles() */ },
  resetInput() { sim.clearTx(); },
};
const bone = new UARTBone(port);
```

- `sim.clkHz`, `sim.leds`, `sim.buttons`: the clock and how many LEDs and buttons the design has. Pins are
  logical: `sim.led(i)` is true when LED `i` is lit, `sim.setButton(i, true)` presses button `i`, whatever
  levels the board uses. `sim.duty(i)` is the share of time LED `i` was lit since it was last asked (a dimmed LED).
- Time passes only in `sim.tick(n)` (`n` clocks). `sim.cycles() / sim.clkHz` is the simulated time. The loop that
  calls `tick` is the front end's, and so are the limits on CPU time and memory (`sim.memoryBytes()`): run the
  simulation in a Worker, which the page can stop.
- The `.wasm` is the publisher's code. `sim.js` hands it a fixed list of imports and refuses a `.wasm` that asks
  for another. It gets simulated time instead of a clock, and a bounded log instead of files. A front end that
  runs other people's designs should keep real time coarse as well: a fixed number of clocks per timer callback,
  with UART bytes and button changes fed in at those callbacks (`docs/spec_sim_abi.md`, Time).

`tests/test_sim_js.py` checks what `sim.js` refuses and hands over; `tests/test_sim_wasm.py` builds a design
and drives it through `uartbone.js`.

## The USB device `jtag.js` takes

`Mpsse.open(usb)` takes the WebUSB `USBDevice` the page chose (`navigator.usb.requestDevice`, filtered with
`npqConnect.usbIds(doc)`), or any object with the members below. Choosing the device, asking for permission,
following connect and disconnect events and telling the user about drivers stay the page's job. Everything past the
device is in `jtag.js`: the FT2232-compatible debugger's vendor requests, the two status bytes in each packet, the
MPSSE commands, the JTAG bridge and the SRAM loading. `tests/test_webusb_js.py` checks it against the Python side.

| Member | What `jtag.js` does with it | What it expects back |
|---|---|---|
| `open()` | opens the device in `Mpsse.open` | a promise |
| `configuration` | `null` until one is selected; then `configuration.interfaces[0].alternate.endpoints` gives the IN endpoint's `packetSize` (64 on the BL702, 512 on the BL616) | as in WebUSB |
| `selectConfiguration(1)` | called when `configuration` is `null` | a promise |
| `claimInterface(0)`, `releaseInterface(0)` | in `Mpsse.open` and `close` | promises |
| `controlTransferOut(setup)` | vendor requests to interface A (`requestType: "vendor"`, `recipient: "device"`, `index: 1`): reset, purge, latency timer, MPSSE mode | a promise; the result is not read |
| `transferOut(2, data)` | MPSSE commands to endpoint 0x02 | `{ status, bytesWritten }`; anything but `status: "ok"` with every byte written is an error |
| `transferIn(1, length)` | answers from endpoint 0x81 | `{ status, data }` with `data` a `DataView`; anything but `status: "ok"` with `data` is an error. It may never settle: `jtag.js` puts its own timeout on it |
| `close()` | in `close`, and to clean up when `Mpsse.open` fails | a promise |

## No board table

A front end needs no table of boards: a `nanopynq-design/2` or `/3` file carries what the host side takes from
`boards.yaml` in Python.

- `link.kind` and `link.baudrate`: `npqConnect.serialOptions(doc)`.
- `link.usb_vid` and `link.usb_pid`: `npqConnect.usbIds(doc)` gives them as numbers for the device chooser's
  filter.
- `bitstream.family`: pass it to `GowinSram.load(fsText, onProgress, doc.bitstream.family)`. The loader then makes
  the checks the Python loader makes for that family, and refuses a family it has no sequence for
  (`GowinUnsupportedFamily`) or a GW1N that needs a power cycle (`GowinNotReady`) before it erases anything. Both
  are the error's `name`.
- The IDCODE is read from the `.fs` and compared with the board's.

A `nanopynq-design/1` file has no family and no USB IDs: `usbIds` returns `null`, and `load` without a family
skips the checks that depend on it. Which boards a page lets users write to, and how large a `.fs` it serves,
stay the page's own decisions.

## Module format

Each file is a classic script, so a page opened from `file://` can load it with `<script src>` (Chrome refuses ES
modules there). It defines the global named above and is also a CommonJS module:

```html
<script src="sdk/js/npq.js"></script>
<script src="sdk/js/connect.js"></script>
```

```js
const npq = require("./sdk/js/npq.js");
const npqConnect = require("./sdk/js/connect.js");
```

The files depend on each other only through the objects they are handed (a checked document, a port, a UARTBone),
not through imports, so they can be loaded in any order.

## Changing it

The `.npq` format (`docs/spec_design_metadata.md`) and the wire protocols have a Python side and a JavaScript side:
a change lands in both, in the same pull request. `tests/test_npq_js.py`, `tests/test_webserial_js.py` and
`tests/test_webusb_js.py` run this code (in Node 20 or later, and in headless Chrome where installed) against the
Python implementation and the shared test inputs.
