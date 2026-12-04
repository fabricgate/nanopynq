"""nanopynq.ui.plan: the groups of the panel and the host rules of spec 5.3, without ipywidgets or a board."""

import copy
import subprocess
import sys

import pytest

from nanopynq.npq import _description
from nanopynq.ui.plan import Field, Register, parse_value, pin_value, plan, rmw_value, wo_value
from tests.test_npq import CAMSTREAM, NINE_K


def _ip_dict(ips: dict) -> dict:
    return {n: _description(n, ip) for n, ip in ips.items()}


def test_9k_base_is_a_table_toggles_and_lamps():
    groups = plan(_ip_dict(NINE_K["ips"]))
    assert [(g.name, g.kind, g.pins) for g in groups] == [
        ("sys", "table", 0),
        ("leds", "toggles", 6),
        ("buttons", "lamps", 2),
    ]
    leds = groups[1].registers[0]
    assert (leds.name, leds.addr, leds.width, leds.access) == ("data", 0x1000, 6, "rw")
    assert [r.name for r in groups[0].registers] == ["id", "version", "scratch", "design_id"]


def test_auto_read_leaves_out_wo_and_read_effect():
    ips = copy.deepcopy(CAMSTREAM["ips"])
    ips["cam_ring"]["registers"]["status"]["read_effect"] = True
    regs = {r.name: r for g in plan(_ip_dict(ips)) if g.name == "cam_ring" for r in g.registers}
    assert not regs["ctrl"].auto_read and not regs["ctrl"].readable and regs["ctrl"].writable  # wo
    assert not regs["status"].auto_read and regs["status"].readable  # read_effect: read only on a click
    assert regs["rseq"].auto_read and regs["wseq"].auto_read and not regs["wseq"].writable


@pytest.mark.parametrize(
    "name, change",
    [
        ("leds", lambda ip: ip["parameters"].pop("width")),
        ("leds", lambda ip: ip["parameters"].update(width=True)),
        ("leds", lambda ip: ip["parameters"].update(width=33)),
        ("leds", lambda ip: ip["registers"].pop("data")),
        ("leds", lambda ip: ip["registers"]["data"].update(access="ro")),
        ("leds", lambda ip: ip["registers"]["data"].update(fields={"lo": {"bit_offset": 0, "bit_width": 2}})),
        ("buttons", lambda ip: ip["registers"]["data"].update(access="wo")),
        ("buttons", lambda ip: ip["registers"]["data"].update(read_effect=True)),
    ],
)
def test_a_gpio_that_does_not_fit_its_widget_is_a_table(name, change):
    ips = copy.deepcopy(NINE_K["ips"])
    change(ips[name])
    kinds = {g.name: g.kind for g in plan(_ip_dict(ips))}
    assert kinds == {"sys": "table", "leds": "toggles", "buttons": "lamps"} | {name: "table"}


def test_pins_never_past_the_data_register():
    ips = copy.deepcopy(NINE_K["ips"])
    ips["leds"]["parameters"]["width"] = 8  # the data register has 6 bits
    assert plan(_ip_dict(ips))[1].pins == 6


def test_fields_come_with_their_access_filled_in():
    ips = copy.deepcopy(NINE_K["ips"])
    ips["sys"]["registers"]["scratch"]["fields"] = {
        "lo": {"bit_offset": 0, "bit_width": 16, "doc": "low half"},
        "hi": {"bit_offset": 16, "bit_width": 16, "access": "wo"},
    }
    scratch = plan(_ip_dict(ips))[0].registers[2]
    assert scratch.fields == (Field("lo", 0, 16, "rw", "low half"), Field("hi", 16, 16, "wo"))
    assert scratch.fields[0].get(0x12345678) == 0x5678 and scratch.fields[1].get(0x12345678) == 0x1234  # rule 1


@pytest.mark.parametrize(
    "text, width, value",
    [
        ("5", 3, 5),
        (" 0x1F ", 5, 31),
        ("0X1f", 5, 31),
        ("007", 3, 7),
        ("8", 3, None),
        ("0x20", 5, None),
        ("", 8, None),
        ("-1", 8, None),
        ("1.0", 8, None),
        ("0x", 8, None),
        ("1e2", 8, None),
        ("0b1", 8, None),
    ],
)
def test_parse_value(text, width, value):
    assert parse_value(text, width) == value


CTRL = Register(
    "ctrl",
    0x10,
    8,
    "rw",
    fields=(Field("a", 0, 2, "rw"), Field("b", 2, 2, "wo"), Field("c", 4, 2, "ro")),  # bits 7:6 in no field
)


def test_rmw_keeps_ro_and_uncovered_bits_and_clears_the_other_wo_fields():
    a, b, _ = CTRL.fields
    assert rmw_value(CTRL, 0xFF, a, 0) == 0xF0  # b (wo) is 0, c (ro) and bits 7:6 as read
    assert rmw_value(CTRL, 0xFF, b, 1) == 0xF7  # the wo field written is the one set
    assert rmw_value(CTRL, 0x00, a, 3) == 0x03


def test_rmw_only_on_a_rw_register():
    with pytest.raises(ValueError, match="rw"):
        rmw_value(Register("cmd", 0, 8, "wo", fields=(Field("go", 0, 1, "wo"),)), 0, Field("go", 0, 1, "wo"), 1)


def test_wo_register_is_written_whole_with_the_missing_fields_0():
    cmd = Register("cmd", 0x14, 8, "wo", fields=(Field("go", 0, 1, "wo"), Field("mode", 4, 2, "wo")))
    assert wo_value(cmd, {"mode": 2}) == 0x20
    assert wo_value(cmd, {"go": 1, "mode": 3}) == 0x31
    assert wo_value(cmd, {}) == 0


def test_pin_value():
    assert pin_value(0b100000, 0, True) == 0b100001
    assert pin_value(0b100001, 5, False) == 0b000001
    assert pin_value(0b1, 0, True) == 0b1


def test_the_plan_imports_without_ipywidgets_and_the_panel_says_what_to_install():
    code = (
        "import sys; sys.modules['ipywidgets'] = None\n"
        "import nanopynq.ui, nanopynq.ui.plan\n"
        "try:\n    import nanopynq.ui.widgets\nexcept ImportError as e:\n    print(e)\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout
    assert 'pip install "nanopynq[ui]"' in out
