"""The panel of nanopynq.ui drawn with ipywidgets: the plan of nanopynq.ui.plan, the bus reads and writes, the polling.

Every read and write runs on the kernel's thread: a widget callback runs to the end before anything else, and the
polling is a task on the kernel's event loop, which runs only when no cell is running or while a cell awaits. So a
read-modify-write is never split by another write to the same register (host rule 3), and the panel never interleaves
with a cell's own reads and writes. Code in another thread that uses the same Overlay can still collide with the
polling: stop() it first.
"""

import asyncio
import html
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

try:
    import ipywidgets as widgets
except ImportError as e:  # the extra is not installed
    raise ImportError('nanopynq.ui needs ipywidgets: pip install "nanopynq[ui]"') from e

from nanopynq.transport import Transport
from nanopynq.ui.plan import Field, Group, Register, parse_value, pin_value, plan, rmw_value, wo_value

if TYPE_CHECKING:
    from nanopynq.overlay import Overlay


def _hex(v: int, bits: int) -> str:
    return f"0x{v:0{(bits + 3) // 4}x}"


def _bits(f: Field) -> str:
    hi = f.bit_offset + f.bit_width - 1
    return f"[{hi}:{f.bit_offset}]" if f.bit_width > 1 else f"[{hi}]"


class Panel:
    """The controls of an Overlay (nanopynq.ui.panel makes one). Jupyter shows its `widget`; stop() ends the polling."""

    def __init__(self, groups: list[Group], transport: Transport, poll_ms: int = 100) -> None:
        self._bus = transport
        self._poll_s = poll_ms / 1000
        self._task: asyncio.Task[None] | None = None
        self._lamps: list[tuple[Register, list[Any]]] = []
        self._quiet = False  # set while the panel itself changes a toggle, so the change is not written back
        self.status = widgets.HTML()  # the errors of the last click, or of the reads when the panel was made
        self.polling = widgets.HTML()  # why the lamps are not polled; no click clears it
        self.widget = widgets.VBox([*(self._group(g) for g in groups), self.status, self.polling])
        self._start()

    def _repr_mimebundle_(self, **kwargs: Any) -> Any:
        return self.widget._repr_mimebundle_(**kwargs)

    # ------------------------------------------------------------ bus

    def _read(self, reg: Register) -> int:
        return self._bus.read(reg.addr)

    def _write(self, reg: Register, value: int) -> None:
        self._bus.write(reg.addr, value)

    def _try(self, where: str, action: Callable[[], None], clicked: bool = True) -> None:
        """Runs an action; an error is shown on the panel, not raised into the widget's callback. A click first clears
        the errors shown before; the reads made with the panel add theirs to the others."""
        if clicked:
            self.status.value = ""
        try:
            action()
        except Exception as e:
            line = html.escape(f"{where}: {type(e).__name__}: {e}")
            self.status.value = f"{self.status.value}<br>{line}" if self.status.value else line

    # ------------------------------------------------------------ groups

    def _group(self, g: Group) -> Any:
        title = f"<b>{html.escape(g.name)}</b> <code>{html.escape(g.type)}</code>"
        head = widgets.HTML(title + (f" {html.escape(g.doc)}" if g.doc else ""))
        body = {"toggles": self._toggles, "lamps": self._lamps_row, "table": self._table}[g.kind](g)
        return widgets.VBox([head, body])

    def _toggles(self, g: Group) -> Any:
        reg = g.registers[0]
        buttons = [widgets.ToggleButton(description=str(i), tooltip=f"{g.name} pin {i}") for i in range(g.pins)]
        state = [0]  # the last value read or written: a wo data register cannot be read back

        def show(v: int) -> None:
            state[0] = v
            self._quiet = True
            try:
                for i, b in enumerate(buttons):
                    b.value = bool(v >> i & 1)
            finally:
                self._quiet = False

        def flip(i: int, on: bool) -> None:
            v = pin_value(self._read(reg) if reg.readable else state[0], i, on)
            self._write(reg, v)
            show(v)

        def changed(i: int, change: dict[str, Any]) -> None:
            if not self._quiet:  # the user's click, not show()
                self._try(f"{g.name} pin {i}", lambda: flip(i, change["new"]))

        for i, b in enumerate(buttons):
            b.observe(lambda change, i=i: changed(i, change), "value")
        if reg.auto_read:
            self._try(g.name, lambda: show(self._read(reg)), clicked=False)
        return widgets.HBox(buttons)

    def _lamps_row(self, g: Group) -> Any:
        lamps = [
            widgets.ToggleButton(description=str(i), disabled=True, tooltip=f"{g.name} pin {i}") for i in range(g.pins)
        ]
        self._lamps.append((g.registers[0], lamps))
        return widgets.HBox(lamps)

    def _table(self, g: Group) -> Any:
        rows = []
        for reg in g.registers:
            rows += self._register_rows(g.name, reg)
        return widgets.VBox(rows)

    def _register_rows(self, ip: str, reg: Register) -> list[Any]:
        where = f"{ip}.{reg.name}"
        label = f"{reg.name} {reg.access}" + (" (read_effect)" if reg.read_effect else "")
        value = widgets.Text(disabled=True, placeholder="not read" if reg.readable else "write-only")
        shown: list[Any] = []  # the field values, in reg.fields order (None for a wo field)
        row = [widgets.HTML(html.escape(label), tooltip=reg.doc or None), value]

        def show(v: int) -> None:
            value.value = _hex(v, reg.width)
            for f, box in zip(reg.fields, shown, strict=True):
                if box is not None:
                    box.value = str(f.get(v)) if reg.readable else ""

        if reg.readable:
            read = widgets.Button(description="Read", tooltip=f"read {where}")
            read.on_click(lambda _: self._try(where, lambda: show(self._read(reg))))
            row.append(read)
        inputs: dict[str, Any] = {}

        def typed(text: str, bits: int) -> int:
            v = parse_value(text, bits)
            if v is None:
                raise ValueError(f"{text!r} is not a value of {bits} bits (decimal or 0x hex)")
            return v

        if reg.writable and not reg.fields:  # a whole-register write: one write, no read (spi_master.data)
            text = widgets.Text(placeholder="value")

            def write_whole() -> None:
                v = typed(text.value, reg.width)
                self._write(reg, v)
                show(v)

            write = widgets.Button(description="Write", tooltip=f"write {where}")
            write.on_click(lambda _: self._try(where, write_whole))
            row += [text, write]
        elif reg.access == "wo" and reg.fields:  # host rule 5: all the fields in one write

            def write_all() -> None:
                given = [f for f in reg.fields if inputs[f.name].value.strip()]
                v = wo_value(reg, {f.name: typed(inputs[f.name].value, f.bit_width) for f in given})
                self._write(reg, v)
                value.value = _hex(v, reg.width)

            write = widgets.Button(description="Write", tooltip=f"write {where}: the fields left empty are 0")
            write.on_click(lambda _: self._try(where, write_all))
            row.append(write)
        out = [widgets.HBox(row)]
        for f in reg.fields:
            fwhere = f"{where}.{f.name}"
            frow = [widgets.HTML(f"&nbsp;&nbsp;{html.escape(f.name)} {_bits(f)} {f.access}", tooltip=f.doc or None)]
            box = widgets.Text(disabled=True) if reg.readable and f.access != "wo" else None
            shown.append(box)
            if box is not None:
                frow.append(box)
            if f.access != "ro":
                inputs[f.name] = widgets.Text(placeholder="value")
                frow.append(inputs[f.name])
            if f.access != "ro" and reg.access == "rw":  # host rules 2 and 4: read, change this field, write back

                def write_field(f: Field = f) -> None:
                    want = typed(inputs[f.name].value, f.bit_width)
                    v = rmw_value(reg, self._read(reg), f, want)
                    self._write(reg, v)
                    show(v)

                write = widgets.Button(description="Write", tooltip=f"write {fwhere}")
                write.on_click(lambda _, fw=fwhere, w=write_field: self._try(fw, w))
                frow.append(write)
            out.append(widgets.HBox(frow))
        if reg.auto_read:
            self._try(where, lambda: show(self._read(reg)), clicked=False)
        return out

    # ------------------------------------------------------------ polling

    def _start(self) -> None:
        if not self._lamps:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # plain Python: nothing would run the task
            if self.poll():
                self.polling.value = "the lamps are not polled: no event loop is running (outside Jupyter); call poll()"
            return
        self._task = loop.create_task(self._run())

    async def _run(self) -> None:
        while self.poll():
            await asyncio.sleep(self._poll_s)

    def poll(self) -> bool:
        """Reads each lamp group's data register once and shows it. On the first error, shows it and returns False (the
        polling then stops: an unplugged board would fail every time)."""
        try:
            for reg, lamps in self._lamps:
                v = self._read(reg)
                for i, lamp in enumerate(lamps):
                    if lamp.value != bool(v >> i & 1):  # only what changed is sent to the front end
                        lamp.value = not lamp.value
        except Exception as e:  # _run ends on False
            self.polling.value = html.escape(f"polling stopped: {type(e).__name__}: {e}")
            return False
        return True

    def stop(self) -> None:
        """Ends the polling of the lamps; the other controls keep working."""
        if self._task is not None:
            self._task.cancel()
            self._task = None


def panel(ol: "Overlay", poll_ms: int = 100) -> Panel:
    return Panel(plan(ol.ip_dict), ol._transport, poll_ms)
