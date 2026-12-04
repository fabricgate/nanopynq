"""The panel's polling in a real Jupyter kernel: it starts from an ordinary cell, runs while a cell awaits, never while
a cell runs synchronous code, and stop() ends it. Needs the ui extra and the ui-test group (uv sync --extra ui
--group ui-test); skipped without them."""

from pathlib import Path

import pytest

pytest.importorskip("ipywidgets")
pytest.importorskip("ipykernel")
nbclient = pytest.importorskip("nbclient")
nbformat = pytest.importorskip("nbformat")

ROOT = Path(__file__).resolve().parents[1]

CELLS = [
    # an ordinary (synchronous) cell starts the panel, as a user would
    """
import asyncio, time
from types import SimpleNamespace
from nanopynq.ui import panel
from tests.fakes import FakeTransport

class Bus(FakeTransport):
    reads = 0
    def read(self, addr):
        Bus.reads += 1
        return super().read(addr)

buttons = {"name": "buttons", "type": "nanopynq:gpio_in:1.0", "phys_addr": 0x2000, "addr_range": 0x1000,
           "parameters": {"width": 2}, "registers": {"data": {"offset": 0, "width": 2, "access": "ro"}}, "streams": {}}
p = panel(SimpleNamespace(ip_dict={"buttons": buttons}, _transport=Bus()), poll_ms=10)
assert p._task is not None, p.polling.value
""",
    "a = Bus.reads\nawait asyncio.sleep(0.3)\nassert Bus.reads > a, (a, Bus.reads)",
    "a = Bus.reads\ntime.sleep(0.3)\nassert Bus.reads == a, (a, Bus.reads)",
    "p.stop()\nawait asyncio.sleep(0.05)\na = Bus.reads\nawait asyncio.sleep(0.3)\nassert Bus.reads == a",
]


def test_polling_runs_only_while_the_kernel_waits(tmp_path, monkeypatch):
    monkeypatch.setenv("JUPYTER_DATA_DIR", str(tmp_path))  # no user kernelspec: the venv's ipykernel runs the cells
    nb = nbformat.v4.new_notebook(cells=[nbformat.v4.new_code_cell(c) for c in CELLS])
    nbclient.NotebookClient(
        nb, timeout=60, kernel_name="python3", resources={"metadata": {"path": str(ROOT)}}
    ).execute()
