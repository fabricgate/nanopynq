"""cocotb tests for the bus ack contract (gateware/sim/sim_ack_top.v): base_regs and every single-cycle slave
share bus_stb with bus_cdc, whose slave answers several clocks late. A slave acks only the strobes that hit it
(base_regs' default slave answers the rest), so the late slave's ack is the first one the master sees.
The pytest entry point needs iverilog: `pytest -m sim`.
"""

from pathlib import Path

import cocotb
import pytest
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, ReadOnly, RisingEdge

HERE = Path(__file__).parent
RTL = HERE.parent.parent / "src" / "nanopynq" / "rtl"
I2C, SLOW, METER = 0x3004, 0x6000, 0x5000  # must equal sim_ack_top.v
START = 1
CLK_NS, SCLK_NS, GATE = 37, 12.3, 100
# the single-cycle slaves (sysinfo and the two GPIOs are inside base_regs)
SLAVES = (
    "regs.si",
    "regs.gpio_leds",
    "regs.gpio_btns",
    "i2c",
    "dvp",
    "mtr",
    "pwm",
    "spi",
    "pat",
    "fb",
    "st",
    "dt",
    "cap",
    "ring",
)
# one address of each slave (capture's and frame_ring's windows too), the late slave, unmapped ones
ADDRS = (
    0x0,
    0x1000,
    0x2000,
    I2C + 4,
    0x4004,
    METER,
    SLOW + 4,
    0x7004,
    0x8000,
    0x9000,
    0xA004,
    0xB004,
    0xC004,
    0x1000C,
    0x18000,
    0x2001C,
    0x21000,
    0x3000,
    0xF000,
)


async def bus_access(dut, addr, data=None):
    await FallingEdge(dut.clk)
    dut.bus_adr.value = addr >> 2
    dut.bus_we.value = data is not None
    dut.bus_dat_w.value = data or 0
    dut.bus_stb.value = 1
    for _ in range(30):
        await RisingEdge(dut.clk)
        await ReadOnly()
        if int(dut.bus_ack.value):
            got = dut.bus_dat_r.value  # X from the windows: their block RAM is not initialised
            break
    else:
        raise TimeoutError(f"no ack for 0x{addr:x}")
    await FallingEdge(dut.clk)
    dut.bus_stb.value = 0
    dut.bus_we.value = 0
    return got


async def bus_read(dut, addr):
    return int(await bus_access(dut, addr))


async def bus_write(dut, addr, value):
    await bus_access(dut, addr, value)


async def setup(dut):
    cocotb.start_soon(Clock(dut.clk, CLK_NS, unit="ns").start())
    cocotb.start_soon(Clock(dut.sclk, SCLK_NS, unit="ns").start())
    dut.bus_stb.value = 0
    dut.bus_we.value = 0
    dut.bus_adr.value = 0
    dut.bus_dat_w.value = 0
    dut.rst.value = 1
    await ClockCycles(dut.clk, 5)
    dut.rst.value = 0
    await ClockCycles(dut.clk, 5)


async def watch_acks(dut, bad):
    """Every clock: a slave that acks must be hit (the address stays on the bus through the ack)."""
    slaves = []
    for path in SLAVES:
        h = dut
        for part in path.split("."):
            h = getattr(h, part)
        slaves.append((path, h))
    while True:
        await RisingEdge(dut.clk)
        await ReadOnly()
        for path, s in slaves:
            ack, hit = s.bus_ack.value, s.hit.value
            if not (ack.is_resolvable and hit.is_resolvable) or (int(ack) and not int(hit)):
                bad.append((path, hex(int(dut.bus_adr.value) << 2), str(ack), str(hit)))


@cocotb.test()
async def only_the_addressed_slave_acks(dut):
    await setup(dut)
    bad = []
    cocotb.start_soon(watch_acks(dut, bad))
    for addr in ADDRS:
        await bus_access(dut, addr)
    assert await bus_read(dut, 0x0) == 0x4E505131
    assert await bus_read(dut, 0xF000) == 0xDEADBEEF
    assert await bus_read(dut, 0x1000C) == 4 * 16  # capture CAPACITY
    assert not bad, bad


@cocotb.test()
async def late_slave_needs_no_masked_strobe(dut):
    await setup(dut)
    await bus_write(dut, SLOW + 4, 0x1234_5678)  # PERIOD of the pwm_timer behind bus_cdc
    await bus_write(dut, SLOW + 8, 0x0000_00A5)  # its DUTY
    assert await bus_read(dut, SLOW + 4) == 0x1234_5678
    assert await bus_read(dut, SLOW + 8) == 0x0000_00A5
    assert await bus_read(dut, 0x0) == 0x4E505131  # and the others still answer


@cocotb.test()
async def i2c_on_an_odd_word_decodes_cmd_and_status(dut):
    await setup(dut)
    await bus_write(dut, I2C, START)  # CMD at BASE + 0x0
    assert await bus_read(dut, I2C + 4) & 1 == 1  # STATUS at BASE + 0x4: busy
    assert await bus_read(dut, I2C) == 0  # CMD is write-only
    for _ in range(500):  # START takes 4 x DIV = 200 clocks, a poll about 2
        if not await bus_read(dut, I2C + 4) & 1:
            break
    else:
        raise TimeoutError("i2c_master stayed busy")


@cocotb.test()
async def clk_meter_with_32_bit_counts(dut):
    await setup(dut)
    await ClockCycles(dut.clk, 3 * GATE + 20)  # the first gate after reset is partial
    assert (await bus_read(dut, METER) >> 8) & 1  # channel 0 has a count
    assert abs(await bus_read(dut, METER + 4) - GATE * CLK_NS / SCLK_NS) <= 1.5


@pytest.mark.sim
def test_sim_bus_ack():
    from cocotb_tools.runner import get_runner

    build = HERE / "sim_build_ack"
    runner = get_runner("icarus")
    runner.build(
        sources=[*sorted(RTL.glob("*.v")), HERE / "sim_ack_top.v"],
        hdl_toplevel="sim_ack_top",
        build_dir=build,
        always=True,
        build_args=["-g2005"],
        timescale=("1ns", "1ps"),
    )
    try:  # runner.test raises SystemExit(1) when any cocotb test fails
        runner.test(
            hdl_toplevel="sim_ack_top",
            test_module="test_bus_ack",
            test_dir=HERE,
            build_dir=build,
            results_xml=build / "results.xml",
            timescale=("1ns", "1ps"),
        )
    except SystemExit as e:
        pytest.fail(f"cocotb tests failed (see the log above): {e}")
