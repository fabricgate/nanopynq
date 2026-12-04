"""What the panel shows for an Overlay's ip_dict, and the register values it writes (spec 5.3, the host rules).

Pure: no ipywidgets and no I/O, so the rules can be tested alone; nanopynq.ui.widgets draws the plan and talks to the
board. One group per IP, in file order:
  toggles  gpio_out: one toggle per pin; writes data, reads it once if the rules allow
  lamps    gpio_in: one lamp per pin; data is read periodically
  table    any other IP: a row per register, and a row per field of a register that has fields
A gpio IP whose width or data register does not fit its widget gets a table, so an odd file cannot break the panel;
so does a gpio_out whose data register has fields, since a toggle's write would not follow host rules 4 and 5.
"""

import re
from dataclasses import dataclass
from typing import Any, Literal

HEX_OR_DEC = re.compile(r"0[xX][0-9a-fA-F]+|[0-9]+")


@dataclass(frozen=True)
class Field:
    name: str
    bit_offset: int
    bit_width: int
    access: str  # filled in from the register when the file leaves it out
    doc: str = ""

    @property
    def mask(self) -> int:
        return ((1 << self.bit_width) - 1) << self.bit_offset

    def get(self, reg_value: int) -> int:
        """Host rule 1: a field is cut out of one read of its register."""
        return (reg_value & self.mask) >> self.bit_offset


@dataclass(frozen=True)
class Register:
    name: str
    addr: int  # the byte address on the bus: the IP's base plus the offset
    width: int
    access: str
    read_effect: bool = False
    doc: str = ""
    fields: tuple[Field, ...] = ()

    @property
    def readable(self) -> bool:
        return self.access != "wo"

    @property
    def writable(self) -> bool:
        return self.access != "ro"

    @property
    def auto_read(self) -> bool:
        """Spec 5.3: wo registers and registers with read_effect are read only when the user asks."""
        return self.readable and not self.read_effect


@dataclass(frozen=True)
class Group:
    kind: Literal["toggles", "lamps", "table"]
    name: str
    type: str
    doc: str
    registers: tuple[Register, ...]  # toggles and lamps: the data register alone
    pins: int = 0  # toggles and lamps


def _register(base: int, name: str, r: dict[str, Any]) -> Register:
    fields = tuple(
        Field(fn, f["bit_offset"], f["bit_width"], f.get("access", r["access"]), f.get("doc", ""))
        for fn, f in r.get("fields", {}).items()
    )
    return Register(
        name, base + r["offset"], r["width"], r["access"], bool(r.get("read_effect")), r.get("doc", ""), fields
    )


def plan(ip_dict: dict[str, dict[str, Any]]) -> list[Group]:
    """The groups for the descriptions of a checked .npq (Overlay.ip_dict)."""
    groups = []
    for name, ip in ip_dict.items():
        regs = [_register(ip["phys_addr"], rn, r) for rn, r in ip["registers"].items()]
        data = next((r for r in regs if r.name == "data"), None)
        width = ip["parameters"].get("width")  # parameters is open: width may be anything the checks let through
        pins = min(width, data.width) if data and type(width) is int and 1 <= width <= 32 else 0
        common = (name, ip["type"], ip.get("doc", ""))
        if data and pins and ip["type"].startswith("nanopynq:gpio_out:") and data.writable and not data.fields:
            groups.append(Group("toggles", *common, (data,), pins))
        elif data and pins and ip["type"].startswith("nanopynq:gpio_in:") and data.auto_read:
            groups.append(Group("lamps", *common, (data,), pins))
        else:
            groups.append(Group("table", *common, tuple(regs)))
    return groups


def parse_value(text: str, width: int) -> int | None:
    """A value typed for `width` bits: decimal or 0x hex, in range. None when it is not one."""
    s = text.strip()
    if not HEX_OR_DEC.fullmatch(s):
        return None
    v = int(s, 0) if s[:2].lower() == "0x" else int(s)
    return v if v < 1 << width else None


def rmw_value(reg: Register, read_value: int, field: Field, value: int) -> int:
    """Host rules 2 and 4: what to write back to the rw register `reg`, read as `read_value`, to set `field` to
    `value`. The other wo fields become 0 (their read value means nothing); ro fields and the bits no field covers keep
    the value read."""
    if reg.access != "rw":
        raise ValueError(f"{reg.name}: only a rw register is read, modified and written back")
    v = read_value
    for f in reg.fields:
        if f.access == "wo":
            v &= ~f.mask
    return (v & ~field.mask) | ((value << field.bit_offset) & field.mask)


def wo_value(reg: Register, values: dict[str, int]) -> int:
    """Host rule 5: a wo register is written whole, in one write: the fields given, 0 for the rest and for the bits no
    field covers."""
    v = 0
    for f in reg.fields:
        v |= (values.get(f.name, 0) << f.bit_offset) & f.mask
    return v


def pin_value(current: int, pin: int, on: bool) -> int:
    """A toggle's write: one pin of `current` (the value read from a rw data register, or the toggles' own state for a
    wo one) set or cleared."""
    return current | (1 << pin) if on else current & ~(1 << pin)
