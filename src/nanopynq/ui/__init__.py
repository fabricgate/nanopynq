"""Jupyter controls for an Overlay, drawn from its .npq (pip install "nanopynq[ui]", which brings ipywidgets).

    from nanopynq.ui import panel
    panel(ol)  # gpio_out pins as toggles, gpio_in pins as lamps, the other IPs' registers and fields as a table

The panel follows the host rules of spec 5.3: wo registers and registers with read_effect are read only when the user
asks, and a field is written by reading its register, changing the field and writing the register back (a wo register:
all its fields in one write). The lamps are read every poll_ms on the kernel's event loop; Panel.stop() ends that.
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from nanopynq.overlay import Overlay
    from nanopynq.ui.widgets import Panel


def panel(ol: "Overlay", poll_ms: int = 100) -> "Panel":
    """The controls of `ol`, shown when it is the last expression of a cell."""
    from nanopynq.ui.widgets import panel as _panel  # ipywidgets only here: nanopynq.ui.plan works without it

    return _panel(ol, poll_ms)
