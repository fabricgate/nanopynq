"""`nanopynq build --sim` without its tools: the written wrapper, the check of the .wasm against what sdk/js/sim.js
opens, and what the build leaves in dist/. tests/test_sim_wasm.py runs the tools."""

import json
from pathlib import Path

import pytest

import nanopynq.build.design as bd
from nanopynq.__main__ import main
from nanopynq.boards import get_board
from nanopynq.build import sim
from nanopynq.errors import BuildError
from tests.test_build_design import design, example, fake_run, tools_ok  # noqa: F401  (fixtures)

PORTS = {
    "clk": ("input", 1),
    "uart_rx": ("input", 1),
    "uart_tx": ("output", 1),
    "led": ("output", 6),
    "btn": ("input", 2),
}


def leb(n: int) -> bytes:
    out = bytearray()
    while True:
        out.append(n & 0x7F | (0x80 if n > 0x7F else 0))
        n >>= 7
        if not n:
            return bytes(out)


def name(s: str) -> bytes:
    return leb(len(s)) + s.encode()


def wasm(imports: list[tuple[str, str, bytes]], exports: list[str]) -> bytes:
    """A valid module with these imports ((module, name, kind and description bytes)) and these exports: each
    export is function 0 (an import, or the one empty function) or memory 0."""

    def section(sid: int, items: list[bytes]) -> bytes:
        body = leb(len(items)) + b"".join(items)
        return bytes([sid]) + leb(len(body)) + body

    own_memory = [] if any(desc[0] == 2 for _, _, desc in imports) else [b"\0\x01"]
    return (
        b"\0asm\x01\0\0\0"
        + section(1, [b"\x60\0\0"])
        + section(2, [name(m) + name(n) + desc for m, n, desc in imports])
        + section(3, [b"\0"])
        + section(5, own_memory)
        + section(7, [name(e) + (b"\x02\0" if e == "memory" else b"\0\0") for e in exports])
        + section(10, [b"\x02\0\x0b"])
    )


FUNC = b"\0\0"
GOOD = wasm([(m, n, FUNC) for m, names in sim.IMPORTS.items() for n in names], sim.EXPORTS)


def test_the_wrapper_gives_the_9k_top_logical_pins():
    text, leds, buttons = sim.wrapper("top", PORTS, get_board("tangnano9k"), 0x556FAE35)
    assert (leds, buttons) == (6, 2)
    assert "top #(.DESIGN_ID(32'h556fae35)) dut (" in text
    assert ".led(led), .btn(~buttons[1:0]));" in text  # the 9K's buttons read 0 when pressed
    assert "assign leds[5:0] = ~led;" in text and "assign leds[31:6] = 26'd0;" in text
    assert text.startswith("// Written by nanopynq build --sim") and text.endswith("endmodule\n")


def test_the_20k_buttons_are_not_inverted():
    text, _, _ = sim.wrapper("top", PORTS, get_board("tangnano20k"), 1)
    assert ".btn(buttons[1:0])" in text and "assign leds[5:0] = ~led;" in text


def test_other_inputs_are_held_at_0_and_other_outputs_left_open():
    ports = {**PORTS, "ext": ("input", 1), "dbg": ("output", 4), "sel": ("input", 3)}
    text, _, _ = sim.wrapper("top", ports, get_board("tangnano9k"), 1)
    assert ".ext(1'd0)" in text and ".sel(3'd0)" in text and "dbg" not in text


def test_a_top_without_leds_or_buttons_has_none():
    ports = {k: v for k, v in PORTS.items() if k not in ("led", "btn")}
    text, leds, buttons = sim.wrapper("top", ports, get_board("tangmega138kpro"), 1)  # no polarity needed
    assert (leds, buttons) == (0, 0) and "assign leds[31:0] = 32'd0;" in text and "buttons[" not in text


def test_32_leds_fill_the_wrapper():
    text, leds, _ = sim.wrapper("top", {**PORTS, "led": ("output", 32)}, get_board("tangnano9k"), 1)
    assert leds == 32 and "assign leds[31:0] = ~led;" in text and "'d0;" not in text


@pytest.mark.parametrize(
    "ports, board, match",
    [
        ({k: v for k, v in PORTS.items() if k != "uart_rx"}, "tangnano9k", "1-bit input uart_rx"),
        ({**PORTS, "clk": ("input", 2)}, "tangnano9k", "1-bit input clk"),
        ({**PORTS, "led": ("output", 33)}, "tangnano9k", "led to be an output of at most 32 bits"),
        ({**PORTS, "btn": ("output", 2)}, "tangnano9k", "btn to be an input"),
        ({**PORTS, "sda": ("inout", 1)}, "tangnano9k", "inout port sda"),
        (PORTS, "tangmega138kpro", "no led_active_low for tangmega138kpro"),
    ],
)
def test_what_cannot_be_simulated_is_named(ports, board, match):
    with pytest.raises(sim.SimError, match=match):
        sim.wrapper("top", ports, get_board(board), 1)


def test_a_top_named_as_the_wrapper_is_refused():
    with pytest.raises(sim.SimError, match="rename the top"):
        sim.wrapper("sim_wrap", PORTS, get_board("tangnano9k"), 1)


def test_ports_come_from_the_elaborated_top():
    top = {"ports": {"clk": {"direction": "input", "bits": [2]}, "led": {"direction": "output", "bits": [3, 4, 5]}}}
    netlist = {"modules": {"top": top}}
    assert sim.ports(netlist, "top") == {"clk": ("input", 1), "led": ("output", 3)}


def test_the_interface_of_a_wasm_is_read():
    b = wasm([("env", "f", FUNC), ("env", "m", b"\x02\x01\x01\x02"), ("env", "g", b"\x03\x7f\0")], ["memory", "x"])
    assert sim.wasm_interface(b) == (
        [("env", "f", "function"), ("env", "m", "memory"), ("env", "g", "global")],
        ["memory", "x"],
    )


def test_a_wasm_sim_js_opens_passes():
    sim.check_wasm(GOOD)
    sim.check_wasm(wasm([("env", "__syscall_dup3", FUNC)], sim.EXPORTS))  # fewer imports are fine


@pytest.mark.parametrize(
    "b, match",
    [
        (wasm([("env", "emscripten_notify_memory_growth", FUNC)], sim.EXPORTS), "imports env.emscripten_notify"),
        (wasm([("wasi_snapshot_preview1", "fd_open", FUNC)], sim.EXPORTS), "imports wasi_snapshot_preview1.fd_open"),
        (wasm([("toString", "x", FUNC)], sim.EXPORTS), "imports toString.x"),
        (wasm([("env", "__syscall_dup3", b"\x02\0\x01")], sim.EXPORTS), r"__syscall_dup3 \(memory\)"),
        (wasm([], [e for e in sim.EXPORTS if e != "sim_pin_duty"]), "lacks the exports sim_pin_duty"),
        (b"not wasm", "not a WebAssembly module"),
        (GOOD[:-3], "cut short or malformed"),
    ],
)
def test_a_wasm_sim_js_would_refuse_fails_the_build(b, match):
    with pytest.raises(sim.SimError, match=match):
        sim.check_wasm(b)


def test_the_harness_ships_in_the_package():
    text = sim.HARNESS.read_text(encoding="utf-8")
    for f in sim.ABI_FUNCTIONS:
        assert f" {f}(" in text, f
    assert f"int sim_abi_version() {{ return {sim.ABI}; }}" in text


@pytest.fixture
def sim_ok(tools_ok, monkeypatch):  # noqa: F811
    """The tools of --sim are there, and build_sim writes a .wasm without them."""

    def build_sim(sources, top_ports, board, work, top, design_id, run):
        work.mkdir(parents=True, exist_ok=True)
        (work / "sim.wasm").write_bytes(GOOD)
        return work / "sim.wasm"

    def build_gowin(sources, constraints, board, work, **kw):  # the CLI passes no `run`: no tool may be started
        work.mkdir(parents=True, exist_ok=True)
        (work / "fake.fs").write_bytes(b"fake bitstream\n")
        return work / "fake.fs"

    monkeypatch.setattr(bd, "build_gowin", build_gowin)
    monkeypatch.setattr(bd, "missing_tools", lambda: [])
    monkeypatch.setattr(bd, "ports", lambda netlist, top: PORTS)
    monkeypatch.setattr(bd, "build_sim", build_sim)
    monkeypatch.setattr(bd, "tool_versions", lambda run: {"verilator": "Verilator 5", "em++": "emcc 7"})


def names(d: Path) -> list[str]:
    return sorted(p.name for p in d.iterdir())


def test_sim_adds_the_wasm_and_its_record(design, sim_ok):  # noqa: F811
    dist = bd.build_design(design, run=fake_run, sim=True)
    assert names(dist) == ["build.json", "pwm.fs", "pwm.npq", "pwm.wasm"]
    record = json.loads((dist / "build.json").read_text())
    assert record["simulation"] == {
        "file": "pwm.wasm",
        "sha256": bd._sha256(dist / "pwm.wasm"),
        "abi": 1,
        "tools": {"verilator": "Verilator 5", "em++": "emcc 7"},
    }
    assert record["command"] == "nanopynq build --sim"


def test_a_build_without_sim_removes_the_older_wasm(design, sim_ok):  # noqa: F811
    bd.build_design(design, run=fake_run, sim=True)
    dist = bd.build_design(design, run=fake_run)  # the .npq is new: the older .wasm was not built with it
    assert names(dist) == ["build.json", "pwm.fs", "pwm.npq"]
    assert "simulation" not in json.loads((dist / "build.json").read_text())


def test_a_failed_simulation_leaves_no_design(design, sim_ok, monkeypatch, capsys):  # noqa: F811
    bd.build_design(design, run=fake_run, sim=True)

    def fails(*a, **kw):
        raise BuildError("sim-verilate", 1, "%Error: top.v:3: Cannot find file containing module: 'rPLL'\n")

    monkeypatch.setattr(bd, "build_sim", fails)
    assert main(["build", "--sim", str(design)]) == 1
    err = capsys.readouterr().err
    assert "Cannot find file containing module: 'rPLL'" in err and "builds without --sim" in err
    assert names(design / "dist") == []


def test_a_top_that_cannot_be_simulated_is_reported_with_the_file(design, sim_ok, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setattr(bd, "ports", lambda netlist, top: {"clk": ("input", 1)})
    monkeypatch.setattr(bd, "build_gowin", lambda *a, **kw: pytest.fail("the bitstream was built first"))
    assert main(["build", "--sim", str(design)]) == 1
    assert "nanopynq.toml: the simulation needs a top with a 1-bit input uart_rx" in capsys.readouterr().err
    assert not (design / "dist").exists()


def test_a_blank_in_the_path_stops_the_simulation_before_the_long_steps(design, sim_ok, monkeypatch, capsys, tmp_path):  # noqa: F811
    folder = design.rename(tmp_path / "my pwm")
    with monkeypatch.context() as m:
        m.setattr(bd, "build_gowin", lambda *a, **kw: pytest.fail("the bitstream was built first"))
        assert main(["build", "--sim", str(folder)]) == 1
    assert "has a blank in its path" in capsys.readouterr().err
    assert names(bd.build_design(folder, run=fake_run)) == ["build.json", "pwm.fs", "pwm.npq"]  # fine without --sim


def test_another_failure_of_verilator_is_not_blamed_on_vendor_primitives(design, sim_ok, monkeypatch, capsys):  # noqa: F811
    def fails(*a, **kw):
        raise BuildError("sim-verilate", 1, "%Error: top.v:1: Cannot find include file: 'defs.vh'\n")

    monkeypatch.setattr(bd, "build_sim", fails)
    assert main(["build", "--sim", str(design)]) == 1
    err = capsys.readouterr().err
    assert "Cannot find include file" in err and "vendor" not in err


def test_sim_without_its_tools_says_which(design, tools_ok, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setattr(bd, "missing_tools", lambda: ["verilator", "em++"])
    assert main(["build", "--sim", str(design)]) == 2
    assert "needs verilator, em++ on PATH" in capsys.readouterr().err
    assert names(bd.build_design(design, run=fake_run)) == ["build.json", "pwm.fs", "pwm.npq"]  # only --sim asks


def test_the_polarity_is_recorded_for_the_boards_the_examples_run_on():
    assert (get_board("tangnano9k").led_active_low, get_board("tangnano9k").btn_active_low) == (True, True)
    assert (get_board("tangnano20k").led_active_low, get_board("tangnano20k").btn_active_low) == (True, False)
    assert get_board("tangnano4k").led_active_low is None  # not recorded: no simulation
