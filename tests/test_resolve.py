import os
from pathlib import Path

import pytest

from nanopynq import Overlay
from nanopynq.resolve import _DESIGNS, bundled_boards, resolve_design


def test_resolve_bundled_camera_design():
    d = resolve_design("camera", "tangnano4k")
    assert d.name == "tangnano4k-camera" and (d / "manifest.yaml").is_file()


def test_base_still_resolves():
    assert resolve_design("base", "tangnano9k").name == "tangnano9k-base"


def test_unknown_bundled_name_is_treated_as_path():
    assert resolve_design("nope", "tangnano4k") == Path("nope")


def test_bundled_name_without_board_lists_boards():
    with pytest.raises(ValueError, match="tangnano4k"):
        Overlay("camera")


def test_bundled_boards_takes_the_name_literally():
    assert "tangnano9k" in bundled_boards("base")
    assert bundled_boards("bas?") == bundled_boards("*") == bundled_boards("[b]ase") == []


def test_board_that_is_not_a_board_name_never_picks_a_folder(tmp_path):
    (tmp_path / "evil-x").mkdir()
    board = os.path.relpath(tmp_path, _DESIGNS) + "/evil"  # _DESIGNS / f"{board}-x" is tmp_path / "evil-x"
    assert resolve_design("x", board) == Path("x")
