import subprocess
import sys
import tempfile
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from nanopynq.boards import get_board
from nanopynq.build.collect import elaborate
from nanopynq.build.crosscheck import crosscheck
from nanopynq.build.gowin import build_gowin, chparam_design_id, yosys_name
from nanopynq.errors import BuildError
from tests.test_npq import NINE_K

BOARDS_DIR = Path(__file__).resolve().parent.parent / "gateware" / "boards"
sys.path.insert(0, str(BOARDS_DIR.parent.parent / "tools"))
import build_base  # noqa: E402


def recorder(fail_on=None, fs_bytes=b"\n"):
    calls, kws = [], []

    def run(cmd, **kw):
        calls.append(cmd)
        kws.append(kw)
        if cmd[0] == "gowin_pack":  # like the real tool: relative outputs land in the cwd it is given
            (Path(kw["cwd"]) / cmd[cmd.index("-o") + 1]).write_bytes(fs_bytes)
        if fail_on and cmd[0] == fail_on:
            return CompletedProcess(cmd, 1, "out", "nextpnr: ERROR boom")
        return CompletedProcess(cmd, 0, "", "")

    run.kws = kws
    return calls, run


def test_build_commands_for_9k(tmp_path):
    calls, run = recorder()
    fs = build_gowin([Path("top.v")], Path("t.cst"), get_board("tangnano9k"), tmp_path, run=run)
    assert fs == tmp_path / "top.fs"
    assert calls[0][:2] == ["yowasp-yosys", "-p"] and 'synth_gowin -top top -json "synth.json"' in calls[0][2]
    assert calls[1] == [
        "yowasp-nextpnr-himbaechel-gowin",
        "--json",
        "synth.json",
        "--write",
        "pnr.json",
        "--device",
        "GW1NR-LV9QN88PC6/I5",
        "--vopt",
        "family=GW1N-9C",
        "--vopt",
        "cst=" + Path("t.cst").resolve().as_posix(),
        "--freq",
        "27",
        "--seed",
        "1",
    ]
    assert calls[2] == ["gowin_pack", "-d", "GW1N-9C", "-c", "-o", "top.fs", "pnr.json"]
    assert all(kw["cwd"] == tmp_path for kw in run.kws)  # yowasp hides the host /tmp: nothing is addressed through it


def test_design_id_is_set_with_chparam_before_synthesis(tmp_path):
    calls, run = recorder()
    build_gowin([Path("top.v")], Path("t.cst"), get_board("tangnano9k"), tmp_path, run=run, design_id=0xABF78D8C)
    assert "; chparam -set DESIGN_ID 32'habf78d8c top; synth_gowin -top top " in calls[0][2]
    calls, run = recorder()
    build_gowin([Path("top.v")], Path("t.cst"), get_board("tangnano9k"), tmp_path, run=run, design_id=0)
    assert "chparam -set DESIGN_ID 32'h00000000 top;" in calls[0][2]
    calls, run = recorder()
    build_gowin([Path("top.v")], Path("t.cst"), get_board("tangnano9k"), tmp_path, run=run)
    assert "chparam" not in calls[0][2]


@pytest.mark.parametrize("bad", [-1, 1 << 32])
def test_design_id_out_of_range_is_an_error(tmp_path, bad):
    calls, run = recorder()
    with pytest.raises(ValueError, match="32-bit"):
        build_gowin([Path("top.v")], Path("t.cst"), get_board("tangnano9k"), tmp_path, run=run, design_id=bad)
    assert not calls


def test_4k_has_no_family_vopt_and_synth_flags(tmp_path):
    calls, run = recorder()
    build_gowin([Path("top.v")], Path("t.cst"), get_board("tangnano4k"), tmp_path, run=run)
    assert not any(a.startswith("family=") for a in calls[1])
    assert "-nolutram -nowidelut" in calls[0][2]
    assert "--mspi_as_gpio" in calls[2] and calls[2][2] == "GW1NS-4"


def test_pnr_checks_timing_at_the_board_clock(tmp_path):
    calls, run = recorder()
    build_gowin([Path("top.v")], Path("t.cst"), get_board("tangmega138kpro"), tmp_path, run=run)
    assert calls[1][calls[1].index("--freq") + 1] == "50"  # clock_hz 50000000; the 9K's 27 is in the test above


@pytest.mark.parametrize("board", ["tangnano9k", "tangnano4k"])
def test_never_randomizes_seed(tmp_path, board):
    calls, run = recorder()
    build_gowin([Path("top.v")], Path("t.cst"), get_board(board), tmp_path, run=run)
    flat = [a for c in calls for a in c]
    assert "-r" not in flat and "--randomize-seed" not in flat
    assert calls[1][-2:] == ["--seed", "1"]


def test_failed_step_raises_build_error_with_log(tmp_path):
    calls, run = recorder(fail_on="yowasp-nextpnr-himbaechel-gowin")
    with pytest.raises(BuildError) as e:
        build_gowin([Path("top.v")], Path("t.cst"), get_board("tangnano9k"), tmp_path, run=run)
    assert (e.value.step, e.value.returncode) == ("pnr", 1)
    assert "ERROR boom" in e.value.log
    assert len(calls) == 2  # pack never ran


def test_fs_is_normalised_to_lf(tmp_path):
    _, run = recorder(fs_bytes=b"a\r\nb\r\n\x00\rc\n")
    fs = build_gowin([Path("top.v")], Path("t.cst"), get_board("tangnano9k"), tmp_path, run=run)
    assert fs.read_bytes() == b"a\nb\n\x00\rc\n"


@pytest.mark.toolchain
@pytest.mark.parametrize("board", ["tangnano4k", "tangnano9k"])
def test_real_blinky_build(tmp_path, board):
    d = BOARDS_DIR / board
    fs = build_gowin([d / "blinky.v"], d / "blinky.cst", get_board(board), tmp_path)
    assert fs.stat().st_size > 1000
    assert b"\r" not in fs.read_bytes()


@pytest.mark.toolchain
def test_real_9k_base_build_with_design_id(tmp_path):
    d = BOARDS_DIR / "tangnano9k"
    fs = build_gowin(
        build_base.sources("tangnano9k", "base"),
        d / "tangnano9k.cst",
        get_board("tangnano9k"),
        tmp_path,
        design_id=0xABF78D8C,
    )
    assert fs.stat().st_size > 1000


@pytest.mark.toolchain
@pytest.mark.parametrize("board, design", [(b, d) for d, spec in build_base.DESIGNS.items() for b in spec[2]])
def test_design_id_reaches_sysinfo_in_every_top(tmp_path, board, design):
    # A top that takes DESIGN_ID but does not hand it down still builds; only the elaborated sysinfo shows it.
    reads = build_base.yosys_reads(build_base.sources(board, design))  # the .sv of ddr3 need -sv and the include dir
    script = f"{reads}; {chparam_design_id(0xABF78D8C)}hierarchy -top top; ls"
    r = subprocess.run(["yowasp-yosys", "-p", script], capture_output=True, text=True, cwd=tmp_path)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    assert f"sysinfo\\DESIGN_ID=32'{0xABF78D8C:032b}" in r.stdout


def test_relative_inputs_resolve_against_the_callers_cwd(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path / "elsewhere"))  # keep these inputs "outside temp"
    calls, run = recorder()
    build_gowin([Path("top.v")], Path("t.cst"), get_board("tangnano9k"), tmp_path / "out", run=run)
    assert f'read_verilog "{(work / "top.v").resolve().as_posix()}"' in calls[0][2]
    assert "cst=" + (work / "t.cst").resolve().as_posix() in calls[1]


def test_inputs_under_the_temp_dir_are_copied_into_out_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path / "tmp"))
    src = tmp_path / "tmp" / "a"
    src.mkdir(parents=True)
    (src / "top.v").write_text("module top; endmodule")
    (src / "t.cst").write_text("cst")
    calls, run = recorder()
    build_gowin([src / "top.v"], src / "t.cst", get_board("tangnano9k"), tmp_path / "out", run=run)
    assert 'read_verilog "top.v"' in calls[0][2] and "cst=t.cst" in calls[1]
    assert (tmp_path / "out" / "top.v").read_text() == "module top; endmodule"
    assert (tmp_path / "out" / "t.cst").read_text() == "cst"


def test_inputs_outside_the_temp_dir_stay_absolute_and_are_not_copied(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path / "tmp"))
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo" / "top.v").write_text("x")
    calls, run = recorder()
    build_gowin(
        [tmp_path / "repo" / "top.v"], tmp_path / "repo" / "t.cst", get_board("tangnano9k"), tmp_path / "out", run=run
    )
    assert f'read_verilog "{(tmp_path / "repo" / "top.v").resolve().as_posix()}"' in calls[0][2]
    assert not (tmp_path / "out" / "top.v").exists()


def test_inputs_already_in_out_dir_are_passed_relative(tmp_path):
    (tmp_path / "top.v").write_text("x")
    calls, run = recorder()
    build_gowin([tmp_path / "top.v"], tmp_path / "t.cst", get_board("tangnano9k"), tmp_path, run=run)
    assert 'read_verilog "top.v"' in calls[0][2] and "cst=t.cst" in calls[1]


def test_same_named_temp_inputs_are_an_error(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path / "tmp"))
    for d in ("a", "b"):
        (tmp_path / "tmp" / d).mkdir(parents=True)
        (tmp_path / "tmp" / d / "top.v").write_text(d)
    calls, run = recorder()
    with pytest.raises(ValueError, match=r"two inputs named 'top.v'"):
        build_gowin(
            [tmp_path / "tmp" / "a" / "top.v", tmp_path / "tmp" / "b" / "top.v"],
            Path("t.cst"),
            get_board("tangnano9k"),
            tmp_path / "out",
            run=run,
        )
    assert not calls


def _yosys_callers(tmp_path, run):
    """The three functions that put paths and top into a yosys -p script; each takes (sources, top)."""
    board = get_board("tangnano9k")
    return {
        "build_gowin": lambda s, top: build_gowin(s, tmp_path / "t.cst", board, tmp_path / "out", top=top, run=run),
        "elaborate": lambda s, top: elaborate(s, tmp_path / "elab", top=top, run=run),
        "crosscheck": lambda s, top: crosscheck(NINE_K["ips"], s, board, tmp_path / "cc", top=top, run=run),
    }


@pytest.mark.skipif(sys.platform == "win32", reason="Windows file names cannot hold these characters")
@pytest.mark.parametrize("caller", ["build_gowin", "elaborate", "crosscheck"])
@pytest.mark.parametrize(
    "folder, name", [("src", 'to"p.v'), ("src", "to\np.v"), ("src", "top.v\\"), ('my"src', "top.v")]
)
def test_a_path_yosys_cannot_take_in_quotes_is_refused_before_yosys_runs(tmp_path, caller, folder, name):
    (tmp_path / folder).mkdir()
    (tmp_path / folder / name).write_text("x")
    calls, run = recorder()
    with pytest.raises(ValueError, match="yosys"):
        _yosys_callers(tmp_path, run)[caller]([tmp_path / folder / name], "top")
    assert calls == []


@pytest.mark.parametrize("caller", ["build_gowin", "elaborate", "crosscheck"])
@pytest.mark.parametrize("top", ["top; shell", "top -json x.json", "", "1top", 'top"'])
def test_top_that_is_not_a_verilog_name_is_refused_before_yosys_runs(tmp_path, caller, top):
    calls, run = recorder()
    with pytest.raises(ValueError, match="top"):
        _yosys_callers(tmp_path, run)[caller]([tmp_path / "top.v"], top)
    assert calls == []


def test_a_path_with_spaces_reaches_yosys_in_quotes(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path / "elsewhere"))  # passed as an absolute path
    (tmp_path / "my designs").mkdir()
    src = tmp_path / "my designs" / "top v.v"
    src.write_text("x")
    calls, run = recorder()
    build_gowin([src], tmp_path / "t.cst", get_board("tangnano9k"), tmp_path / "out", run=run)
    assert f'read_verilog "{src.resolve().as_posix()}"' in calls[0][2]


@pytest.mark.parametrize(
    "name, want",
    [
        ("top.v", "top.v"),
        ("src[1]/top.v", "src[[]1]/top.v"),
        ("x*/t?.v", "x[*]/t[?].v"),
        ("/abs/p[1]/top.v", "/abs/p[[]1]/top.v"),
        ("a]b/top.v", "a]b/top.v"),  # a lone ] is not special to glob
        ("+/top.v", "[+]/top.v"),  # yosys reads +/ from its share dir
        ("~/top.v", "[~]/top.v"),  # and ~/ from $HOME
        ("a/+/~/top.v", "a/+/~/top.v"),
        ("~top.v", "~top.v"),
    ],
)
def test_yosys_name_makes_read_verilog_read_the_name_as_written(name, want):
    assert yosys_name(name) == want


@pytest.mark.parametrize("caller", ["build_gowin", "elaborate", "crosscheck"])
def test_read_verilog_gets_the_glob_characters_escaped(tmp_path, monkeypatch, caller):
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path / "elsewhere"))  # passed as an absolute path
    src = tmp_path / "src[1]" / "top.v"
    src.parent.mkdir()
    src.write_text("x")
    calls, run = recorder(fail_on="yowasp-yosys")
    with pytest.raises(BuildError):
        _yosys_callers(tmp_path, run)[caller]([src], "top")
    escaped = src.resolve().as_posix().replace("src[1]", "src[[]1]")
    assert f'read_verilog "{escaped}"' in calls[0][-1]


def test_the_cst_reaches_nextpnr_as_written(tmp_path, monkeypatch):  # nextpnr does not glob-expand its arguments
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path / "elsewhere"))
    cst = tmp_path / "pins[1]" / "t.cst"
    calls, run = recorder()
    build_gowin([tmp_path / "top.v"], cst, get_board("tangnano9k"), tmp_path / "out", run=run)
    assert "cst=" + cst.resolve().as_posix() in calls[1]


@pytest.mark.toolchain
@pytest.mark.parametrize(
    "path, sibling",
    [
        ("src[1]/top.v", None),
        ("src[1]/top.v", "src1/top.v"),  # unescaped, yosys read src1/top.v instead
        ("x*/top.v", None),
        ("x*/top.v", "xy/top.v"),  # unescaped, yosys read both
        ("q?/top.v", None),
        ("q?/top.v", "qz/top.v"),
        ("top[1].v", "top1.v"),
        ("+/top.v", None),
        ("~/top.v", None),
    ],
)
def test_yosys_reads_the_source_it_is_given(tmp_path, path, sibling):
    if sys.platform == "win32" and any(c in path for c in "*?"):
        pytest.skip("Windows file names cannot hold * or ?")
    for name, o in ((path, 1), (sibling, 0)):
        if name:  # a sibling read as well redefines the module: an error
            (tmp_path / name).parent.mkdir(exist_ok=True)
            (tmp_path / name).write_text(f"module intended(output o); assign o = {o}; endmodule\n")
    elab = elaborate([tmp_path / path], tmp_path, top="intended")
    assert elab["modules"]["intended"]["attributes"]["src"].startswith(f"{path}:")
