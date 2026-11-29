"""cocotb race/protocol tests directly on src/nanopynq/rtl/jtag_bridge.v with a controlled multi-cycle slave.

The pytest entry point needs iverilog: `pytest -m sim`.
"""

from pathlib import Path

import cocotb
import pytest
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, RisingEdge
from test_jtag_bridge import DONE, HALF, Tap, cmd

HERE = Path(__file__).parent
RTL = HERE.parent.parent / "src" / "nanopynq" / "rtl"


async def setup_bridge(dut, half=HALF):
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    for s in (dut.jtag_tck, dut.jtag_tdi, dut.jtag_shift_dr, dut.jtag_update_dr, dut.bus_ack, dut.bus_dat_r):
        s.value = 0
    dut.jtag_enable.value = 1
    dut.rst.value = 1
    await ClockCycles(dut.clk, 5)
    dut.rst.value = 0
    await ClockCycles(dut.clk, 5)
    return Tap(dut, half)


@cocotb.test()
async def ack_during_shift_dr_does_not_corrupt_tdo_or_incoming_cmd(dut):
    """A late bus_ack arriving mid-Shift-DR must not overwrite sr (neither TDO nor the incoming command)."""
    tap = await setup_bridge(dut)
    await tap.dr_scan(cmd(0x1000))
    assert int(dut.bus_stb.value) == 1 and int(dut.bus_adr.value) == (0x1000 >> 2)

    # Start scan 2 carrying a new write command; fire bus_ack for scan 1 halfway through Shift-DR.
    next_cmd = cmd(0x2000, write=True, data=0xAABBCCDD)
    for state in ("select", "capture", "shift"):
        await tap.clock(0, state)
    out = 0
    for i in range(64):
        if i == 20:
            await FallingEdge(dut.clk)
            dut.bus_dat_r.value = 0x12345678
            dut.bus_ack.value = 1
            await FallingEdge(dut.clk)
            dut.bus_ack.value = 0
            dut.bus_dat_r.value = 0
        bit = await tap.clock((next_cmd >> i) & 1, "shift" if i < 63 else "exit1")
        out |= bit << i
    # TDO must stay 0 throughout scan 2 (no mid-shift injection of 0x12345678).
    assert out == 0, hex(out)
    await tap.clock(0, "update")
    await tap.clock(0, "idle")
    # Scan 2's command must launch intact at Update-DR.
    assert int(dut.bus_stb.value) == 1
    assert int(dut.bus_adr.value) == (0x2000 >> 2)
    assert int(dut.bus_we.value) == 1
    assert int(dut.bus_dat_w.value) == 0xAABBCCDD


@cocotb.test()
async def update_dr_while_bus_stb_high_does_not_mutate_bus(dut):
    """An Update-DR arriving while a previous bus_stb is still pending must leave bus_* untouched."""
    tap = await setup_bridge(dut)
    await tap.dr_scan(cmd(0x1000, write=True, data=0x11111111))
    assert int(dut.bus_stb.value) == 1

    # Second scan arrives before bus_ack.
    out = await tap.dr_scan(cmd(0x2000, write=True, data=0x22222222))
    assert out == 0
    assert int(dut.bus_stb.value) == 1
    assert int(dut.bus_adr.value) == (0x1000 >> 2)
    assert int(dut.bus_we.value) == 1
    assert int(dut.bus_dat_w.value) == 0x11111111

    # Now ack the first transaction and verify the next scan sees DONE.
    await FallingEdge(dut.clk)
    dut.bus_ack.value = 1
    await FallingEdge(dut.clk)
    dut.bus_ack.value = 0
    await ClockCycles(dut.clk, 2)
    assert int(dut.bus_stb.value) == 0
    assert await tap.dr_scan(0) == DONE


@cocotb.test()
async def ack_coinciding_with_update_dr_does_not_drop_new_transaction(dut):
    """bus_stb && bus_ack on the exact same clk cycle as Update-DR tck_fall must still launch the new command."""
    tap = await setup_bridge(dut)
    await tap.dr_scan(cmd(0x1000))
    assert int(dut.bus_stb.value) == 1

    # Shift in scan 2 up through exit1.
    next_cmd = cmd(0x2000, write=True, data=0x55AA55AA)
    for state in ("select", "capture", "shift"):
        await tap.clock(0, state)
    for i in range(64):
        await tap.clock((next_cmd >> i) & 1, "shift" if i < 63 else "exit1")

    # Drive the update TCK cycle manually and pulse bus_ack on the exact clk edge where tck_fall fires.
    dut.jtag_tck.value = 1
    dut.jtag_tdi.value = 0
    dut.jtag_shift_dr.value = 0
    dut.jtag_update_dr.value = 1
    await ClockCycles(dut.clk, HALF)
    dut.jtag_tck.value = 0
    for _ in range(HALF + 2):
        await FallingEdge(dut.clk)
        if int(dut.tck_fall.value) == 1:
            dut.bus_dat_r.value = 0xDEADBEEF
            dut.bus_ack.value = 1
            await RisingEdge(dut.clk)
            await FallingEdge(dut.clk)
            dut.bus_ack.value = 0
            break
    else:
        raise AssertionError("tck_fall never fired during update")

    await ClockCycles(dut.clk, 1)
    assert int(dut.bus_stb.value) == 1
    assert int(dut.bus_adr.value) == (0x2000 >> 2)
    assert int(dut.bus_we.value) == 1
    assert int(dut.bus_dat_w.value) == 0x55AA55AA


@pytest.mark.sim
def test_sim_jtag_bridge_races():
    from cocotb_tools.runner import get_runner

    build = HERE / "sim_build_jtag_races"
    runner = get_runner("icarus")
    runner.build(
        sources=[RTL / "jtag_bridge.v"],
        hdl_toplevel="jtag_bridge",
        build_dir=build,
        always=True,
        build_args=["-g2005"],
        timescale=("1ns", "1ps"),
    )
    try:
        runner.test(
            hdl_toplevel="jtag_bridge",
            test_module="test_jtag_bridge_races",
            test_dir=HERE,
            build_dir=build,
            results_xml=build / "results.xml",
            timescale=("1ns", "1ps"),
        )
    except SystemExit as e:
        pytest.fail(f"cocotb tests failed (see the log above): {e}")
