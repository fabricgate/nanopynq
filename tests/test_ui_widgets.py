"""nanopynq.ui.widgets against a bus that records every read and write: the host rules of spec 5.3 as bus traffic."""

import asyncio
import copy
from types import SimpleNamespace

import pytest

pytest.importorskip("ipywidgets")

from nanopynq.npq import _description, design_id
from nanopynq.ui import panel
from nanopynq.ui.plan import plan
from nanopynq.ui.widgets import Panel
from tests.fakes import FakeTransport
from tests.test_npq import NINE_K

IPS = copy.deepcopy(NINE_K["ips"])  # sys, leds (gpio_out, 6 pins at 0x1000), buttons (gpio_in, 2 pins at 0x2000)
IPS["spi"] = {
    "base": "0x8000",
    "type": "nanopynq:spi_master:1.0",
    "registers": {
        "data": {"offset": "0x4", "width": 32, "access": "rw"},  # a write starts a transfer: never read back
        "status": {"offset": "0x8", "width": 1, "access": "ro"},
    },
}
IPS["dev"] = {
    "base": "0x9000",
    "type": "acme:dev:1.0",
    "registers": {
        "ctrl": {
            "offset": "0x0",
            "width": 8,
            "access": "rw",
            "fields": {  # bits 7:6 in no field
                "a": {"bit_offset": 0, "bit_width": 2},
                "b": {"bit_offset": 2, "bit_width": 2, "access": "wo"},
                "c": {"bit_offset": 4, "bit_width": 2, "access": "ro"},
            },
        },
        "cmd": {
            "offset": "0x4",
            "width": 8,
            "access": "wo",
            "fields": {"go": {"bit_offset": 0, "bit_width": 1}, "mode": {"bit_offset": 4, "bit_width": 2}},
        },
        "fifo": {"offset": "0x8", "width": 8, "access": "ro", "read_effect": True},
        "kick": {"offset": "0xc", "width": 1, "access": "wo"},
    },
}
design_id(IPS)  # the ips pass the checks of a .npq
CTRL, CMD, FIFO, KICK, SPI_DATA, LEDS, BUTTONS = 0x9000, 0x9004, 0x9008, 0x900C, 0x8004, 0x1000, 0x2000


class Bus(FakeTransport):
    def __init__(self, regs=None, fail_at=None):
        super().__init__(regs)
        self.log: list[tuple] = []
        self.fail_at = fail_at

    def read(self, addr):
        self.log.append(("r", addr))
        if addr == self.fail_at:
            raise OSError("the board is gone")
        return super().read(addr)

    def write(self, addr, value):
        self.log.append(("w", addr, value))
        super().write(addr, value)


def _panel(regs=None, poll_ms=100, **kw) -> tuple[Panel, Bus]:
    bus = Bus(regs, **kw)
    return Panel(plan({n: _description(n, ip) for n, ip in IPS.items()}), bus, poll_ms), bus


def _all(w):
    yield w
    for c in getattr(w, "children", ()):
        yield from _all(c)


def _find(p: Panel, cls: str, tooltip: str):
    found = [w for w in _all(p.widget) if type(w).__name__ == cls and w.tooltip == tooltip]
    assert len(found) == 1, (cls, tooltip, len(found))
    return found[0]


def _inputs(p: Panel, register_tooltip: str):
    """The value boxes on the row of the button with that tooltip, and the rows of its fields."""
    rows = [w for w in _all(p.widget) if type(w).__name__ == "HBox"]
    row = next(r for r in rows if any(getattr(c, "tooltip", None) == register_tooltip for c in r.children))
    return [c for c in row.children if type(c).__name__ == "Text" and not c.disabled]


def test_creation_reads_only_what_the_rules_allow():
    p, bus = _panel()
    reads = {a for op, a, *_ in bus.log if op == "r"}
    assert not [e for e in bus.log if e[0] == "w"]
    assert {FIFO, CMD, KICK}.isdisjoint(reads)  # read_effect and wo: not read unless the user asks
    assert {LEDS, BUTTONS, SPI_DATA, CTRL, 0x8008, 0x0, 0x4, 0x8, 0xC} == reads
    assert p._task is None and "not polled" in p.polling.value  # no event loop here: one poll, no task
    assert p.status.value == ""


def test_poll_reads_the_lamps_only_and_shows_them():
    p, bus = _panel({BUTTONS: 0b10})
    bus.log.clear()
    assert p.poll()
    assert bus.log == [("r", BUTTONS)]
    assert [_find(p, "ToggleButton", f"buttons pin {i}").value for i in range(2)] == [False, True]


def test_a_toggle_is_a_read_modify_write_of_its_pin():
    p, bus = _panel({LEDS: 0b100000})
    assert _find(p, "ToggleButton", "leds pin 5").value
    bus.log.clear()
    _find(p, "ToggleButton", "leds pin 0").value = True
    assert bus.log == [("r", LEDS), ("w", LEDS, 0b100001)]  # and showing the result writes nothing more


def test_a_register_without_fields_is_one_write_and_no_read():
    p, bus = _panel()
    bus.log.clear()
    (box,) = _inputs(p, "write spi.data")
    box.value = "0x9f"
    _find(p, "Button", "write spi.data").click()
    assert bus.log == [("w", SPI_DATA, 0x9F)]


def test_a_field_of_a_rw_register_is_written_back_with_rules_2_and_4():
    p, bus = _panel({CTRL: 0xFF})
    bus.log.clear()
    (a,) = _inputs(p, "write dev.ctrl.a")
    a.value = "0"
    _find(p, "Button", "write dev.ctrl.a").click()
    assert bus.log == [("r", CTRL), ("w", CTRL, 0xF0)]  # b (wo) 0, c (ro) and bits 7:6 as read


def test_a_wo_register_with_fields_is_one_write_with_the_rest_0():
    p, bus = _panel()
    bus.log.clear()
    rows = [w for w in _all(p.widget) if type(w).__name__ == "HBox"]
    mode = next(r for r in rows if type(r.children[0]).__name__ == "HTML" and "mode" in r.children[0].value)
    next(c for c in mode.children if type(c).__name__ == "Text").value = "2"
    _find(p, "Button", "write dev.cmd: the fields left empty are 0").click()
    assert bus.log == [("w", CMD, 0x20)]


def test_a_read_effect_register_is_read_on_a_click_only():
    p, bus = _panel({FIFO: 7})
    assert ("r", FIFO) not in bus.log
    bus.log.clear()
    _find(p, "Button", "read dev.fifo").click()
    assert bus.log == [("r", FIFO)]


def test_a_bad_value_writes_nothing_and_says_why():
    p, bus = _panel()
    bus.log.clear()
    (box,) = _inputs(p, "write dev.kick")
    box.value = "2"  # kick has 1 bit
    _find(p, "Button", "write dev.kick").click()
    assert bus.log == [] and "not a value of 1 bits" in p.status.value


def test_the_first_poll_error_stops_the_polling_and_is_shown():
    p, _ = _panel(fail_at=BUTTONS)
    assert "polling stopped: OSError: the board is gone" in p.polling.value
    assert not p.poll()
    _find(p, "ToggleButton", "leds pin 0").value = True  # a click that works does not hide it
    assert "polling stopped" in p.polling.value and p.status.value == ""


def test_a_read_error_when_the_panel_is_made_stays_shown_after_the_reads_that_work():
    p, _ = _panel(fail_at=0x0)  # sys.id; the reads after it work
    assert p.status.value == "sys.id: OSError: the board is gone"


def test_the_polling_is_a_task_on_the_running_loop_and_stop_ends_it():
    async def main():
        p, bus = _panel(poll_ms=5)
        assert p._task is not None
        await asyncio.sleep(0.05)
        polled = bus.log.count(("r", BUTTONS))
        p.stop()
        await asyncio.sleep(0.05)
        return polled, bus.log.count(("r", BUTTONS)), p

    polled, after, p = asyncio.run(main())
    assert polled > 1 and after == polled and p._task is None


def test_panel_takes_an_overlay():
    bus = Bus()
    ol = SimpleNamespace(ip_dict={n: _description(n, ip) for n, ip in IPS.items()}, _transport=bus)
    p = panel(ol, poll_ms=10)
    assert isinstance(p, Panel) and p._poll_s == 0.01 and bus.log
    assert "application/vnd.jupyter.widget-view+json" in p._repr_mimebundle_()
