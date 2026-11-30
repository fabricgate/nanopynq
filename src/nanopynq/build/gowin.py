import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

from nanopynq.boards import BoardInfo
from nanopynq.errors import BuildError

VERILOG_ID = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")
# what can end or break a "..." in a yosys -p script (yosys has no escapes); Windows paths come with forward slashes
UNQUOTABLE = re.compile(r'["\\\x00-\x1f\x7f]')
# what read_verilog does not read as written, even in "...": glob characters, and a leading +/ (yosys' share dir) or ~/
YOSYS_GLOB = re.compile(r"[*?\[]|^[+~](?=/)")


def check_top(top: str) -> None:
    """top goes into yosys scripts unquoted: only a plain Verilog module name is safe there."""
    if type(top) is not str or not VERILOG_ID.fullmatch(top):
        raise ValueError(f"top: {top!r} is not a Verilog module name")


def yosys_name(name: str) -> str:
    """name as read_verilog must be given it to read that file and only that one.

    YoWASP's yosys glob-expands read_verilog's file names, on Windows too: a sibling that matches a '[', '*' or '?'
    is read instead of the file, or as well. Each of those (and a leading '+' or '~' before a '/') goes in brackets,
    which glob matches literally. Where glob cannot list the folder holding such a name (one without read
    permission, or / under YoWASP), yosys falls back to the bracketed name and stops with "not found" instead of
    reading the file.
    """
    return YOSYS_GLOB.sub(lambda m: f"[{m[0]}]", name)


def tool_path(p: Path, out_dir: Path, copied: dict[str, Path]) -> str:
    """Path of an input as the tools (run with cwd=out_dir) must be given it.

    yowasp-runtime maps its own temp dir over the WASM-side /tmp, hiding the host temp dir, so an input
    under it is copied into out_dir; one already in out_dir is passed relative; any other is absolute.
    Raises ValueError for a path with a '"', '\\' or control character, which a yosys script cannot hold.
    '[', '*' and '?' are fine: read_verilog gets yosys_name() of the result, and nextpnr does not glob-expand.
    """
    p = Path(p).resolve()
    if UNQUOTABLE.search(p.as_posix()):
        raise ValueError(f"{str(p)!r}: yosys cannot be given a path with '\"', '\\' or a control character; rename it")
    if p.is_relative_to(out_dir):
        return p.relative_to(out_dir).as_posix()
    if not p.is_relative_to(Path(tempfile.gettempdir()).resolve()):
        return p.as_posix()
    if copied.get(p.name, p) != p:
        raise ValueError(f"two inputs named {p.name!r} under the temp dir ({copied[p.name]} and {p}); rename one")
    copied[p.name] = p
    shutil.copyfile(p, out_dir / p.name)
    return p.name


def chparam_design_id(design_id: int | None, top: str = "top") -> str:
    """yosys command that sets top's DESIGN_ID (sysinfo +0xc), or "" for None (the RTL default, 0)."""
    if design_id is None:
        return ""
    if not 0 <= design_id <= 0xFFFF_FFFF:
        raise ValueError(f"design_id {design_id!r} is not a 32-bit unsigned value")
    return f"chparam -set DESIGN_ID 32'h{design_id:08x} {top}; "


def build_gowin(
    sources: list[Path],
    cst: Path,
    board: BoardInfo,
    out_dir: Path,
    top: str = "top",
    seed: int = 1,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    design_id: int | None = None,
) -> Path:
    """Verilog -> .fs via YoWASP yosys / nextpnr-himbaechel-gowin / Apicula gowin_pack.

    design_id: sets the top module's DESIGN_ID parameter; a top without one makes yosys stop with an error.
    Place and route checks timing at the board clock: a design too slow for it raises BuildError at pnr.

    All paths go to the tools as forward-slash strings (YoWASP's WASI runtime needs that on Windows).
    """
    check_top(top)
    chparam = chparam_design_id(design_id, top)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    # The tools run with cwd=out_dir and write their outputs by relative name (see tool_path for inputs).
    abs_out, copied = out_dir.resolve(), dict[str, Path]()
    synth_json, pnr_json, fs_name = "synth.json", "pnr.json", f"{top}.fs"
    fs = out_dir / fs_name

    reads = " ".join(f'"{yosys_name(tool_path(s, abs_out, copied))}"' for s in sources)
    synth = (
        f'read_verilog {reads}; {chparam}synth_gowin -top {top} -json "{synth_json}" {" ".join(board.synth_args)}'
    ).rstrip()
    pnr = ["yowasp-nextpnr-himbaechel-gowin", "--json", synth_json, "--write", pnr_json, "--device", board.device]
    if board.family:
        pnr += ["--vopt", f"family={board.family}"]
    freq = f"{board.clock_hz / 1e6:g}"  # without --freq, nextpnr checks timing at 12 MHz
    pnr += ["--vopt", "cst=" + tool_path(cst, abs_out, copied), "--freq", freq, "--seed", str(seed)]
    pack = ["gowin_pack", "-d", board.pack_device, *board.pack_args, "-o", fs_name, pnr_json]

    for step, cmd in (("synth", ["yowasp-yosys", "-p", synth]), ("pnr", pnr), ("pack", pack)):
        r = run(cmd, capture_output=True, text=True, cwd=out_dir)
        if r.returncode != 0:
            raise BuildError(step, r.returncode, (r.stdout or "") + (r.stderr or ""))
    # Apycula writes the .fs in text mode (CRLF on Windows); LF is the canonical form so the hash is OS-independent.
    fs.write_bytes(fs.read_bytes().replace(b"\r\n", b"\n"))
    return fs
