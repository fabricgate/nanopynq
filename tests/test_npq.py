import copy
import json
import re
import sys
from importlib.resources import files
from pathlib import Path

import pytest

from nanopynq import npq as npq_mod
from nanopynq.errors import ManifestError, NpqError
from nanopynq.manifest import load_manifest
from nanopynq.npq import Npq, design_id, load_design, load_npq, parse_npq, write_npq

SPEC = Path(__file__).resolve().parents[1] / "docs" / "spec_design_metadata.md"


def _spec_json(heading: str) -> dict:
    text = SPEC.read_text(encoding="utf-8")
    return json.loads(re.search(re.escape(heading) + r".*?```json\n(.*?)```", text, re.S).group(1))


NINE_K = _spec_json("### 6.1 `tangnano9k-base`")
CAMSTREAM = _spec_json("### 6.2 `tangnano4k-camstream`")
# conftest.MANIFEST's ips in the .npq form (sysinfo 1.0, no design_id register)
IPS = {
    "sys": {
        "base": "0x0000",
        "type": "nanopynq:sysinfo:1.0",
        "registers": {
            "id": {"offset": "0x0", "width": 32, "access": "ro"},
            "version": {"offset": "0x4", "width": 32, "access": "ro"},
        },
    },
    "leds": {
        "base": "0x1000",
        "type": "nanopynq:gpio_out:1.0",
        "parameters": {"width": 6},
        "registers": {"data": {"offset": "0x0", "width": 6, "access": "rw"}},
    },
    "buttons": {
        "base": "0x2000",
        "type": "nanopynq:gpio_in:1.0",
        "parameters": {"width": 2},
        "registers": {"data": {"offset": "0x0", "width": 2, "access": "ro"}},
    },
}
USB = {"usb_vid": "0x0403", "usb_pid": "0x6010"}  # every board in boards.yaml
UART = {"kind": "uart", "baudrate": 115200, **USB}
JTAG = {"kind": "jtag", **USB}


def _write(folder: Path, ips=IPS, board="tangnano9k", link=UART, family="gw1n") -> Path:
    fs = folder / "base.fs"
    fs.write_bytes(b"dummy bitstream")
    return write_npq(fs, board, family, link, ips)


def as_format_1(npq: Path) -> Path:
    """Rewrite a written .npq as nanopynq-design/1: no family, no USB IDs (the design_id does not cover them)."""
    doc = json.loads(npq.read_text(encoding="utf-8"))
    doc["format"] = "nanopynq-design/1"
    del doc["bitstream"]["family"], doc["link"]["usb_vid"], doc["link"]["usb_pid"]
    npq.write_text(json.dumps(doc), encoding="utf-8")
    return npq


# ---------------------------------------------------------------- design_id: the spec's own examples


def test_spec_example_values():
    assert design_id(NINE_K["ips"]) == int(NINE_K["design_id"], 16) == 0xABF78D8C
    assert design_id(CAMSTREAM["ips"]) == int(CAMSTREAM["design_id"], 16) == 0xCA950154
    four_k = copy.deepcopy(NINE_K["ips"])  # tangnano4k-base: 9K's ips with one LED (spec 5.4)
    four_k["leds"]["parameters"]["width"] = four_k["leds"]["registers"]["data"]["width"] = 1
    assert design_id(four_k) == 0x79D574B7


def test_spec_step3_bytes():
    from nanopynq.npq import _canonical

    step3 = re.search(r"手順 3 のバイト列.*?```\n(.*?)```", SPEC.read_text(encoding="utf-8"), re.S).group(1).strip()
    assert _canonical(NINE_K["ips"]).decode("utf-8") == step3


def test_design_id_ignores_doc_and_sees_base():
    ips = copy.deepcopy(NINE_K["ips"])
    ips["leds"]["doc"] = "six LEDs"
    ips["leds"]["registers"]["data"]["doc"] = "one bit per LED"
    assert design_id(ips) == 0xABF78D8C
    ips["buttons"]["base"] = "0x3000"  # spec 5.4's own example (leds at 0x1004) now overlaps buttons: V9
    assert design_id(ips) != 0xABF78D8C


@pytest.mark.parametrize(
    "ips, rule",
    [
        ({}, "V3"),
        ({"sys": {"base": "0x0", "type": "nanopynq:sysinfo:1.0", "parameters": {"w": 6.0}}}, "V4"),
        ({1: {}}, "V5"),
        ({"sys": {"base": 0, "type": "nanopynq:sysinfo:1.0"}}, "V7"),
    ],
)
def test_design_id_checks_the_ips_first(ips, rule):
    with pytest.raises(NpqError) as e:
        design_id(ips)
    assert e.value.rule == rule


def test_design_id_deep_or_cyclic_ips_is_v1():
    deep, cyclic = copy.deepcopy(IPS), copy.deepcopy(IPS)
    x = deep["leds"]["parameters"]["x"] = []
    for _ in range(5000):
        x.append([])
        x = x[0]
    loop = cyclic["leds"]["parameters"]["x"] = []
    loop.append(loop)
    for ips in (deep, cyclic):
        with pytest.raises(NpqError, match=r"^V1 at ips"):
            design_id(ips)


def test_text_nested_past_the_recursion_limit_is_v1():
    with pytest.raises(NpqError, match=r"^V1 at"):
        parse_npq(b'{"a":' + b"[" * 200000 + b"]" * 200000 + b"}")


def test_write_refuses_to_overwrite_its_input(tmp_path):
    fs = tmp_path / "x.npq"
    fs.write_bytes(b"dummy bitstream")
    with pytest.raises(ManifestError, match="overwrite"):
        write_npq(fs, "tangnano9k", "gw1n", UART, IPS)
    assert fs.read_bytes() == b"dummy bitstream"


# ---------------------------------------------------------------- load_npq


def test_load_has_the_manifest_fields_and_the_same_ips(tmp_design):
    npq = load_npq(_write(tmp_design))
    m = load_manifest(tmp_design)
    assert isinstance(npq, Npq)
    assert (npq.board, npq.bitstream, npq.sha256, npq.ips) == (m.board, m.bitstream, m.sha256, m.ips)
    assert npq.link == UART
    assert npq.design_id == design_id(IPS)


def test_load_from_folder_or_file(tmp_path):
    p = _write(tmp_path)
    assert load_npq(tmp_path) == load_npq(p)


def test_read_effect_kept_only_when_true(tmp_path):
    ips = copy.deepcopy(IPS)
    ips["leds"]["registers"]["data"]["read_effect"] = True
    ips["buttons"]["registers"]["data"]["read_effect"] = False
    regs = load_npq(_write(tmp_path, ips)).ips
    assert regs["leds"]["registers"]["data"]["read_effect"] is True
    assert "read_effect" not in regs["buttons"]["registers"]["data"]


def test_doc_and_fields_kept_only_when_present(tmp_path):
    ips = copy.deepcopy(CAMSTREAM["ips"])
    ips["leds"]["doc"] = "the LED"
    ips["cam_ring"]["streams"]["video"]["doc"] = "frames from the ring"
    data = ips["leds"]["registers"]["data"]
    data["doc"] = "one bit per LED"
    data["fields"] = {"led0": {"bit_offset": 0, "bit_width": 1, "doc": "the first"}}
    ips["sys"]["registers"]["scratch"]["fields"] = {"lo": {"bit_offset": 0, "bit_width": 16, "access": "wo"}}
    ips["cam_i2c"]["registers"]["cmd"]["fields"] = {"go": {"bit_offset": 15, "bit_width": 1}}
    got = load_npq(_write(tmp_path, ips, board="tangnano4k", link=JTAG)).ips
    assert got["leds"]["doc"] == "the LED" and got["cam_ring"]["streams"]["video"]["doc"] == "frames from the ring"
    assert got["leds"]["registers"]["data"] == {
        "offset": 0,
        "width": 1,
        "access": "rw",
        "doc": "one bit per LED",
        "fields": {"led0": {"bit_offset": 0, "bit_width": 1, "access": "rw", "doc": "the first"}},  # access filled in
    }
    assert got["sys"]["registers"]["scratch"]["fields"] == {"lo": {"bit_offset": 0, "bit_width": 16, "access": "wo"}}
    assert got["cam_i2c"]["registers"]["cmd"]["fields"] == {"go": {"bit_offset": 15, "bit_width": 1, "access": "wo"}}
    assert "doc" not in got["sys"] and set(got["sys"]["registers"]["id"]) == {"offset", "width", "access"}


def test_write_is_format_3_only_when_a_register_has_fields(tmp_path):
    ips = copy.deepcopy(IPS)
    ips["buttons"]["registers"]["data"]["fields"] = {}  # the item alone is unknown to a /2 reader (V6)
    doc = json.loads(_write(tmp_path, ips).read_bytes())
    assert doc["format"] == "nanopynq-design/3"
    assert doc["design_id"] == f"0x{design_id(IPS):08x}"  # fields are not in the design_id (spec 5.4)
    assert json.loads(_write(tmp_path).read_bytes())["format"] == "nanopynq-design/2"
    doc["format"] = "nanopynq-design/2"
    with pytest.raises(NpqError) as e:
        parse_npq(json.dumps(doc).encode())
    assert (e.value.rule, e.value.where) == ("V6", "ips.buttons.registers.data.fields")


@pytest.mark.parametrize("names", [[], ["a.npq", "b.npq"]])
def test_folder_needs_exactly_one_npq(tmp_path, names):
    for n in names:
        (tmp_path / n).write_text("{}")
    with pytest.raises(ManifestError, match=f"found {len(names)}"):
        load_npq(tmp_path)


def test_missing_path(tmp_path):
    with pytest.raises(ManifestError, match="cannot read"):
        load_npq(tmp_path / "none.npq")


def test_fs_changed_is_v12(tmp_path):
    p = _write(tmp_path)
    (tmp_path / "base.fs").write_bytes(b"another bitstream")
    with pytest.raises(NpqError, match=r"^V12 at bitstream\.sha256") as e:
        load_npq(p)
    assert str(p) in e.value.__notes__[0]


def test_fs_missing_is_v12(tmp_path):
    p = _write(tmp_path)
    (tmp_path / "base.fs").unlink()
    with pytest.raises(NpqError, match="not found") as e:
        load_npq(p)
    assert e.value.rule == "V12"


SYMLINKS = pytest.mark.skipif(sys.platform == "win32", reason="symbolic links need privileges on Windows")
DESIGNS = Path(str(files("nanopynq").joinpath("data/designs")))


def _link_files(src: Path, dst: Path) -> Path:
    """Lay out `dst` as uv's link-mode=symlink does: a real folder whose files are absolute links into `src`."""
    dst.mkdir(parents=True)
    for f in src.iterdir():
        (dst / f.name).symlink_to(f.resolve())
    return dst


@SYMLINKS
# sub/: not directly in the folder; .hidden: in it, but under a name bitstream.file cannot give
@pytest.mark.parametrize("target", ["../outside.fs", "../missing.fs", "sub/real.fs", ".hidden"])
def test_fs_that_links_out_of_the_folder_is_v12(tmp_path, target):
    folder = tmp_path / "design"
    folder.mkdir()
    p = _write(folder)
    fs = folder / "base.fs"
    if target == "../missing.fs":
        fs.unlink()
    else:
        (folder / target).parent.mkdir(exist_ok=True)
        fs.rename(folder / target)  # the same bytes, so only the link itself is wrong
    fs.symlink_to(target)
    with pytest.raises(NpqError, match="symbolic link") as e:
        load_npq(p)
    assert (e.value.rule, e.value.where) == ("V12", "bitstream.file")


@SYMLINKS
@pytest.mark.parametrize("fs_in", ["b", "a/sub"])  # a/sub: the .fs must sit directly in the folder, not below it
def test_npq_and_fs_linked_into_different_folders_is_v12(tmp_path, fs_in):
    a, b, site = tmp_path / "a", tmp_path / fs_in, tmp_path / "site"
    for d in (a, b, site):
        d.mkdir()
    _write(a)
    (a / "base.fs").rename(b / "base.fs")
    (site / "base.npq").symlink_to(a / "base.npq")
    (site / "base.fs").symlink_to(b / "base.fs")
    with pytest.raises(NpqError, match="symbolic link") as e:  # even for a bundled design
        load_npq(site, bundled=True)
    assert e.value.rule == "V12"


@SYMLINKS
def test_fs_that_is_a_symbolic_link_loop_is_v12(tmp_path):
    p = _write(tmp_path)
    (tmp_path / "base.fs").unlink()
    (tmp_path / "base.fs").symlink_to("base.fs")
    with pytest.raises(NpqError) as e:  # where depends on the Python: 3.11 and 3.12 cannot resolve a loop
        load_npq(p)
    assert e.value.rule == "V12"


@SYMLINKS
@pytest.mark.parametrize("linked", ["fs", "npq"])
def test_links_that_stay_next_to_the_npq_load(tmp_path, linked):
    folder = tmp_path / "design"
    folder.mkdir()
    p = _write(folder)
    if linked == "fs":  # a link to another file of the same folder
        (folder / "base.fs").rename(folder / "real.fs")
        (folder / "base.fs").symlink_to("real.fs")
    else:  # only the .npq is a link; the .fs is the folder's own file
        p.rename(tmp_path / "base.npq")
        p.symlink_to(tmp_path / "base.npq")
    assert load_npq(p).sha256 is not None


@SYMLINKS
def test_design_laid_out_with_links_like_uv_loads_only_when_bundled(tmp_path):
    """uv's link-mode=symlink: real folders in site-packages, each file an absolute link into the cache. A user's
    folder may not do this: its .npq could link to a valid .npq that someone put next to any file of the user's."""
    cache = tmp_path / "cache" / "design"
    cache.mkdir(parents=True)
    _write(cache)
    site = _link_files(cache, tmp_path / "site" / "design")
    for p in (site, site / "base.npq"):
        m = load_npq(p, bundled=True)
        assert m.sha256 is not None and m.bitstream == (cache / "base.fs").resolve()
        with pytest.raises(NpqError, match="symbolic link") as e:
            load_npq(p)
        assert e.value.rule == "V12"


@SYMLINKS
@pytest.mark.parametrize("name", sorted(p.name for p in DESIGNS.iterdir() if p.is_dir()))
def test_every_bundled_design_loads_when_installed_with_links(tmp_path, name):
    site = _link_files(DESIGNS / name, tmp_path / name)
    m = load_design(site, bundled=True)
    assert m.sha256 is not None and m.bitstream == (DESIGNS / name / "base.fs").resolve()
    with pytest.raises(ManifestError, match=r"symbolic link|escapes"):  # the same layout as a user's folder
        load_design(site)


def test_fs_larger_than_max_fs_is_v12_and_up_to_it_is_read(tmp_path, monkeypatch):
    p = _write(tmp_path)
    size = (tmp_path / "base.fs").stat().st_size
    monkeypatch.setattr(npq_mod, "MAX_FS", size)
    assert load_npq(p).sha256 is not None
    monkeypatch.setattr(npq_mod, "MAX_FS", size - 1)
    with pytest.raises(NpqError, match="larger than") as e:
        load_npq(p)
    assert e.value.rule == "V12"


def test_the_largest_bundled_fs_is_well_within_max_fs():
    designs = Path(str(files("nanopynq").joinpath("data/designs")))
    assert max(p.stat().st_size for p in designs.glob("*/*.fs")) * 4 < npq_mod.MAX_FS


def test_v11_comes_before_v12(tmp_path):
    p = _write(tmp_path)
    (tmp_path / "base.fs").write_bytes(b"another bitstream")
    p.write_text(p.read_text(encoding="utf-8").replace('"0x1000"', '"0x3000"'), encoding="utf-8")
    with pytest.raises(NpqError) as e:
        load_npq(p)
    assert e.value.rule == "V11"


def test_error_names_rule_and_place(tmp_path):
    p = _write(tmp_path)
    p.write_text(p.read_text(encoding="utf-8").replace('"width": 6,', '"width": 33,'), encoding="utf-8")
    with pytest.raises(NpqError, match=r"^V8 at ips\.leds\.registers\.data\.width: ") as e:
        load_npq(p)
    assert (e.value.rule, e.value.where) == ("V8", "ips.leds.registers.data.width")


def test_more_than_1_mib_is_v1(tmp_path):
    p = _write(tmp_path)
    p.write_bytes(p.read_bytes() + b" " * (1 << 20))
    with pytest.raises(NpqError, match=r"^V1 at"):
        load_npq(p)


# ---------------------------------------------------------------- write_npq


def test_write_is_checked_and_fixed_bytes(tmp_path):
    p = _write(tmp_path)
    first = p.read_bytes()
    assert p.name == "base.npq"
    assert parse_npq(first)["design_id"] == f"0x{design_id(IPS):08x}"
    assert first.endswith(b"}\n") and b"\r" not in first
    assert list(json.loads(first)) == ["format", "board", "bitstream", "link", "design_id", "ips"]
    assert _write(tmp_path).read_bytes() == first


def test_write_is_format_2_with_the_family_and_the_usb_ids(tmp_path):
    doc = json.loads(_write(tmp_path, family="gw2a").read_bytes())
    assert doc["format"] == "nanopynq-design/2"
    assert list(doc["bitstream"]) == ["file", "sha256", "family"] and doc["bitstream"]["family"] == "gw2a"
    assert doc["link"] == UART
    npq = load_npq(tmp_path)
    assert (npq.family, npq.link) == ("gw2a", UART)


def test_format_1_is_still_read_and_has_neither(tmp_path):
    with_them = _write(tmp_path)
    did = load_npq(with_them).design_id
    npq = load_npq(as_format_1(with_them))
    assert npq.family is None and npq.link == {"kind": "uart", "baudrate": 115200}
    assert npq.design_id == did  # the new items are not in the design_id (spec 5.2.1)


@pytest.mark.parametrize(
    "kw",
    [
        {"family": "GW1N"},
        {"family": ""},
        {"link": {"kind": "uart", "baudrate": 115200}},
        {"link": {**UART, "usb_vid": 0x0403}},
        {"link": {**UART, "usb_pid": "0x60100"}},
    ],
)
def test_write_needs_the_family_and_the_usb_ids_as_the_spec_writes_them(tmp_path, kw):
    with pytest.raises(NpqError, match=r"^V3 at (bitstream\.family|link\.usb_)"):
        _write(tmp_path, **kw)
    assert not (tmp_path / "base.npq").exists()


def test_write_keeps_the_ips_order(tmp_path):
    # same dict by ==, other insertion order: other bytes, same design_id
    first = _write(tmp_path).read_bytes()
    second = _write(tmp_path, dict(reversed(IPS.items()))).read_bytes()
    assert first != second
    assert parse_npq(first)["design_id"] == parse_npq(second)["design_id"]


def test_write_jtag_has_no_baudrate(tmp_path):
    assert load_npq(_write(tmp_path, board="tangnano4k", link=JTAG)).link == JTAG


@pytest.mark.parametrize(
    "kw, rule",
    [
        ({"board": "Tang\ud800"}, "V3"),
        ({"link": {"kind": "uart", "baudrate": 115200.0}}, "V3"),
        ({"link": {"kind": "jtag", "baudrate": 115200}}, "V3"),
        ({"ips": {"leds": IPS["leds"]}}, "V10"),
    ],
)
def test_write_rejects_and_leaves_no_file(tmp_path, kw, rule):
    with pytest.raises(NpqError) as e:
        _write(tmp_path, **kw)
    assert e.value.rule == rule
    assert not (tmp_path / "base.npq").exists()
