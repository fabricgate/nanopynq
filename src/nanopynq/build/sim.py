"""`nanopynq build --sim`: the design's own top -> dist/<name>.wasm, a simulation with the fixed C ABI of
docs/spec_sim_abi.md that sdk/js/sim.js opens.

The top is not changed: a written wrapper (sim_wrap.v) gives it the DESIGN_ID of the .npq and turns the board's
LED and button polarity (boards.yaml led_active_low / btn_active_low) into lit = 1 and pressed = 1. Verilator
turns it into C++, Emscripten into one stand-alone .wasm. Both tools come from PATH; pip does not install them.
"""

import shutil
import subprocess
from collections.abc import Callable
from importlib.resources import files
from pathlib import Path
from typing import Any

from nanopynq.boards import BoardInfo, uart_link
from nanopynq.errors import BuildError

ABI = 1
WRAP = "sim_wrap"
PINS = 32  # sim_wrap's leds and buttons are 32 bits wide; the harness is told how many the top has
HARNESS = Path(str(files("nanopynq").joinpath("data/sim/harness.cpp")))
SIM_TOOLS = ("verilator", "em++", "make")
# What a simulation .wasm may import: sdk/js/sim.js refuses any other (tests/test_sim_js.py keeps the two lists
# the same). Emscripten's STANDALONE_WASM with the Verilator runtime needs these and no more.
IMPORTS = {
    "wasi_snapshot_preview1": [
        "proc_exit",
        "clock_time_get",
        "fd_close",
        "fd_write",
        "fd_read",
        "environ_sizes_get",
        "environ_get",
        "fd_seek",
        "fd_fdstat_get",
    ],
    "env": ["__syscall_dup3"],
}
ABI_FUNCTIONS = [
    "sim_abi_version",
    "sim_clk_hz",
    "sim_pin_count",
    "sim_init",
    "sim_tick",
    "sim_uart_rx_push",
    "sim_uart_tx_pop",
    "sim_uart_tx_clear",
    "sim_set_pin",
    "sim_get_pin",
    "sim_pin_duty",
    "sim_cycles",
]
EXPORTS = ["memory", "_initialize", *ABI_FUNCTIONS]


class SimError(ValueError):
    """The design cannot be simulated as it is (its top, its board), or the .wasm is not what sim.js opens."""


def missing_tools() -> list[str]:
    return [t for t in SIM_TOOLS if shutil.which(t) is None]


def ports(netlist: dict[str, Any], top: str) -> dict[str, tuple[str, int]]:
    """The top's ports from yosys' JSON: name -> (direction, width)."""
    return {name: (p["direction"], len(p["bits"])) for name, p in netlist["modules"][top]["ports"].items()}


def wrapper(top: str, top_ports: dict[str, tuple[str, int]], board: BoardInfo, design_id: int) -> tuple[str, int, int]:
    """sim_wrap.v for the top, and how many LEDs and buttons it has. The top's clk, uart_rx and uart_tx go
    through; led and btn (either may be missing) get the board's polarity; other inputs are held at 0 and other
    outputs left open."""
    if top == WRAP:
        raise SimError(f"top: the simulation's wrapper is named {WRAP}; rename the top")
    for name, direction in (("clk", "input"), ("uart_rx", "input"), ("uart_tx", "output")):
        if top_ports.get(name) != (direction, 1):
            raise SimError(
                f"the simulation needs a top with a 1-bit {direction} {name} (the UART link); {top} has none. "
                "Designs that talk over JTAG only cannot be simulated yet."
            )
    widths = dict[str, int]()
    for name, direction, key in (("led", "output", "led_active_low"), ("btn", "input", "btn_active_low")):
        widths[name] = 0
        if name not in top_ports:
            continue
        if top_ports[name][0] != direction or top_ports[name][1] > PINS:
            raise SimError(f"the simulation needs {name} to be an {direction} of at most {PINS} bits")
        if getattr(board, key) is None:
            raise SimError(f"board: boards.yaml has no {key} for {board.board_id}, which the simulation needs")
        widths[name] = top_ports[name][1]
    n_led, n_btn = widths["led"], widths["btn"]
    conns = [".clk(clk)", ".uart_rx(uart_rx)", ".uart_tx(uart_tx)"]
    body = list[str]()
    if n_led:
        body.append(f"    wire [{n_led - 1}:0] led;")
        conns.append(".led(led)")
    if n_btn:
        inv = "~" if board.btn_active_low else ""
        conns.append(f".btn({inv}buttons[{n_btn - 1}:0])")
    for name, (direction, width) in top_ports.items():
        if name in ("clk", "uart_rx", "uart_tx", "led", "btn"):
            continue
        if direction == "input":
            conns.append(f".{name}({width}'d0)")
        elif direction != "output":
            raise SimError(f"the simulation cannot drive the top's {direction} port {name}")
    body.append(f"    {top} #(.DESIGN_ID(32'h{design_id:08x})) dut ({', '.join(conns)});")
    if n_led:
        inv = "~" if board.led_active_low else ""
        body.append(f"    assign leds[{n_led - 1}:0] = {inv}led;")
    if n_led < PINS:
        body.append(f"    assign leds[{PINS - 1}:{n_led}] = {PINS - n_led}'d0;")
    text = (
        f"// Written by nanopynq build --sim: {top} with logical pins (lit = 1, pressed = 1).\n"
        f"module {WRAP}(input clk, input uart_rx, output uart_tx, "
        f"output [{PINS - 1}:0] leds, input [{PINS - 1}:0] buttons);\n" + "\n".join(body) + "\nendmodule\n"
    )
    return text, n_led, n_btn


def check_paths(sources: list[Path], work: Path) -> None:
    """SimError when a path has a blank: Verilator's makefile refuses to build there, and names the files in it."""
    for p in [work, *sources]:
        if any(c.isspace() for c in str(p.resolve())):
            raise SimError(
                f"{str(p.resolve())!r} has a blank in its path, which the simulation's build (GNU Make) cannot "
                "take; move the design or the installation"
            )


def _leb(b: bytes, i: int) -> tuple[int, int]:
    v = shift = 0
    while True:
        v |= (b[i] & 0x7F) << shift
        shift += 7
        i += 1
        if not b[i - 1] & 0x80:
            return v, i


def _name(b: bytes, i: int) -> tuple[str, int]:
    n, i = _leb(b, i)
    return b[i : i + n].decode("utf-8"), i + n


def _limits(b: bytes, i: int) -> int:
    flags, i = _leb(b, i)
    _, i = _leb(b, i)
    if flags & 1:
        _, i = _leb(b, i)
    return i


def wasm_interface(b: bytes) -> tuple[list[tuple[str, str, str]], list[str]]:
    """A .wasm's imports as (module, name, kind) and the names of its exports."""
    kinds = {0: "function", 1: "table", 2: "memory", 3: "global", 4: "tag"}
    if b[:8] != b"\0asm\x01\0\0\0":
        raise SimError("not a WebAssembly module (version 1)")
    imports, exports, i = list[tuple[str, str, str]](), list[str](), 8
    try:
        while i < len(b):
            section = b[i]
            size, i = _leb(b, i + 1)
            end = i + size
            if end > len(b):
                raise IndexError
            if section == 2:
                count, i = _leb(b, i)
                for _ in range(count):
                    module, i = _name(b, i)
                    name, i = _name(b, i)
                    kind = b[i]
                    i += 1
                    if kind == 0:
                        _, i = _leb(b, i)
                    elif kind == 1:
                        i = _limits(b, i + 1)
                    elif kind == 2:
                        i = _limits(b, i)
                    elif kind == 3:
                        i += 2
                    elif kind == 4:
                        _, i = _leb(b, i + 1)
                    else:
                        raise SimError(f"import {module}.{name} has the unknown kind {kind}")
                    imports.append((module, name, kinds[kind]))
            elif section == 7:
                count, i = _leb(b, i)
                for _ in range(count):
                    name, i = _name(b, i)
                    _, i = _leb(b, i + 1)
                    exports.append(name)
            i = end
    except (IndexError, UnicodeDecodeError):
        raise SimError("the WebAssembly module is cut short or malformed") from None
    return imports, exports


def check_wasm(b: bytes) -> None:
    """SimError unless sdk/js/sim.js would open the .wasm: only the imports of IMPORTS, every export of EXPORTS."""
    imports, exports = wasm_interface(b)
    for module, name, kind in imports:
        if kind != "function" or name not in IMPORTS.get(module, []):
            raise SimError(
                f"the .wasm imports {module}.{name} ({kind}), which sdk/js/sim.js refuses; "
                "another Emscripten or Verilator version than the tested ones may need more imports"
            )
    lacking = [e for e in EXPORTS if e not in exports]
    if lacking:
        raise SimError(f"the .wasm lacks the exports {', '.join(lacking)}")


def _run(step: str, cmd: list[str], cwd: Path, run: Callable[..., subprocess.CompletedProcess[str]]) -> None:
    r = run(cmd, capture_output=True, text=True, cwd=cwd)
    if r.returncode != 0:
        raise BuildError(step, r.returncode, (r.stdout or "") + (r.stderr or ""))


def tool_versions(run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run) -> dict[str, str | None]:
    """The first line each tool prints for --version, for build.json."""
    out = dict[str, str | None]()
    for tool in ("verilator", "em++"):
        r = run([tool, "--version"], capture_output=True, text=True)
        out[tool] = (r.stdout or "").strip().splitlines()[0] if r.returncode == 0 and (r.stdout or "").strip() else None
    return out


def build_sim(
    sources: list[Path],
    top_ports: dict[str, tuple[str, int]],
    board: BoardInfo,
    work: Path,
    top: str,
    design_id: int,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> Path:
    """The checked simulation .wasm of the design, in `work`. SimError when the top or the board cannot be
    simulated or the .wasm is not what sim.js opens; BuildError (step sim-verilate or sim-compile) when a tool
    fails, e.g. on a vendor primitive, which Verilator has no model of."""
    text, n_led, n_btn = wrapper(top, top_ports, board, design_id)
    check_paths(sources, work)
    uart = uart_link(board)
    if uart is None:  # build_design refuses such boards before this
        raise SimError(f"board: {board.board_id} has no UART link")
    if work.exists():  # object files of an earlier top or earlier flags must not be linked in
        shutil.rmtree(work)
    work.mkdir(parents=True)
    (work / f"{WRAP}.v").write_bytes(text.encode("utf-8"))
    defines = (
        f"-DSIM_CLK_HZ={board.clock_hz} -DSIM_BIT={round(board.clock_hz / uart['baudrate'])} "
        f"-DSIM_LEDS={n_led} -DSIM_BUTTONS={n_btn}"
    )
    _run(
        "sim-verilate",
        [
            "verilator", "--cc", "--exe", "-O3", "--x-assign", "0", "--x-initial", "0",
            "--top-module", WRAP, "-Wno-fatal", "-Wno-lint", "-Wno-style",
            "--Mdir", "obj", "-o", "sim.wasm", "-CFLAGS", defines,
            # `include looks next to the file that includes, as in yosys
            *dict.fromkeys(f"-I{p.resolve().parent}" for p in sources),
            *[str(p.resolve()) for p in sources], f"{WRAP}.v", str(HARNESS),
        ],
        work,
        run,
    )  # fmt: skip
    exported = ",".join(f"_{f}" for f in ABI_FUNCTIONS)
    _run(
        "sim-compile",
        [
            "make", "-C", "obj", "-f", f"V{WRAP}.mk", "CXX=em++", "LINK=em++",
            # what a native build would add and a single-threaded stand-alone .wasm must not have
            "CFG_CXXFLAGS_NO_UNUSED=", "CFG_CXXFLAGS_NO_MODULES=",
            "CFG_LDLIBS_THREADS=", "CFG_LDFLAGS_DYNAMIC=", "CFG_LDLIBS_DYNAMIC=",
            "OPT_FAST=-O2", "OPT_SLOW=-O2", "OPT_GLOBAL=-O2",
            f"LDFLAGS=-O2 -sSTANDALONE_WASM --no-entry -sEXPORTED_FUNCTIONS={exported}",
        ],
        work,
        run,
    )  # fmt: skip
    wasm = work / "obj" / "sim.wasm"
    check_wasm(wasm.read_bytes())
    return wasm
