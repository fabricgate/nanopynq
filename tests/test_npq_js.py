"""Conformance of the browser .npq reader (sdk/js/npq.js) against the shared inputs of
tests/test_npq_conformance.py, in Node and in headless Chrome (file:// page, so crypto.subtle and TextDecoder are the
browser's). The place is not compared (spec 5.9). The IP description is compared with Python's in Node."""

import base64
import json
import random
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from nanopynq.npq import _compute_id, _description, parse_npq
from tests.jsrun import ROOT, SDK, chrome_dump, node, pre
from tests.test_npq_conformance import CASES, _contents, _mutant, _result

VECTORS_FILE = Path(__file__).parent / "data" / "npq_vectors.json"
RUNNER = Path(__file__).parent / "js" / "run_npq_vectors.js"
VECTORS = json.loads(VECTORS_FILE.read_text(encoding="utf-8"))

_NODE = """
const reader = require(process.argv[1]);
const { runNpqVectors } = require(process.argv[2]);
const vectors = JSON.parse(require("fs").readFileSync(process.argv[3], "utf8"));
runNpqVectors(reader, vectors).then((out) => console.log(JSON.stringify(out)));
"""

_PAGE = """<!doctype html>
<meta charset="utf-8">
<pre id="out">pending</pre>
<script src="{npq}"></script>
<script src="{runner}"></script>
<script>
const VECTORS = {vectors};
runNpqVectors(npq, VECTORS).then(
  (out) => {{ document.getElementById("out").textContent = JSON.stringify(out); }},
  (e) => {{ document.getElementById("out").textContent = "crash " + e; }});
</script>
"""


_DESCRIBE = """
const npq = require(process.argv[1]);
const files = JSON.parse(require("fs").readFileSync(process.argv[2], "utf8"));
(async () => {
  const out = {};
  for (const [name, b64] of Object.entries(files)) {
    const { ips } = await npq.readNpq(Buffer.from(b64, "base64"));
    out[name] = Object.fromEntries(Object.entries(ips).map(([n, ip]) => [n, npq.description(n, ip)]));
  }
  // JSON drops a key whose value is undefined and writes -0 as 0: mark both so that they cannot pass for Python's
  console.log(JSON.stringify(out, (k, v) => (v === undefined ? "<undefined>" : Object.is(v, -0) ? "<-0>" : v)));
})();
"""

# What the description does with an IP, each of which some passing input must show
DESCRIPTION_RULES = {
    "read_effect true",
    "read_effect false",
    "field with access",
    "field without access",
    "ip doc",
    "register doc",
    "field doc",
    "streams",
    "no addr_range",
    "constructor",
    "-0 list item",
    "-0 stream value",
    "-0 bit_offset",
}

# -0 where the shared inputs have none: (the shared input, its text, the same with -0). JSON.parse keeps -0, Python
# reads 0, and each of the three goes through its own code in npq.description.
MINUS_ZERO_INPUTS = {
    "minus_zero_list_item": ("list_parameters", '"clkout_126m", 3,', '"clkout_126m", -0,'),
    "minus_zero_stream_value": ("stream_scalar_items", '"count": -3', '"count": -0'),
    "minus_zero_bit_offset": ("v3_fields", '"led0": {"bit_offset": 0,', '"led0": {"bit_offset": -0,'),
}
MINUS_ZERO = object()  # what _minus_zero_rules reads -0 as: no value of an input is equal to it


def _minus_zero_input(case: str, old: str, new: str) -> bytes:
    """The shared input `case` with `old` written as `new`, and the design_id of what it then holds."""
    text = CASES[case]["text"]
    assert text.count(old) == 1
    text = text.replace(old, new)
    doc = json.loads(text)
    assert text.count(doc["design_id"]) == 1
    return text.replace(doc["design_id"], f"0x{_compute_id(doc['ips']):08x}").encode("utf-8")


def _minus_zero_rules(data: bytes) -> Iterator[str]:
    """The places of a passing input that have -0 and their own code in npq.description. From the text: parse_npq
    gives 0 for -0, as Python's json does."""
    doc = json.loads(data, parse_int=lambda s: MINUS_ZERO if s == "-0" else int(s))
    for ip in doc["ips"].values():
        if any(MINUS_ZERO in v for v in ip.get("parameters", {}).values() if type(v) is list):
            yield "-0 list item"
        if any(v is MINUS_ZERO for s in ip.get("streams", {}).values() for v in s.values()):
            yield "-0 stream value"
        fields = [f for r in ip.get("registers", {}).values() for f in r.get("fields", {}).values()]
        if any(f["bit_offset"] is MINUS_ZERO for f in fields):
            yield "-0 bit_offset"


def _rules(ips: dict[str, Any]) -> Iterator[str]:
    """The rules of the description that `ips`, from a passing input, use."""
    for ipn, ip in ips.items():
        names = {ipn, *ip.get("parameters", {}), *ip.get("streams", {})}
        if "doc" in ip:
            yield "ip doc"
        if ip.get("streams"):
            yield "streams"
        if "addr_range" not in ip:
            yield "no addr_range"
        for rn, r in ip.get("registers", {}).items():
            names |= {rn, *r.get("fields", {})}
            if "read_effect" in r:
                yield f"read_effect {str(r['read_effect']).lower()}"
            if "doc" in r:
                yield "register doc"
            for f in r.get("fields", {}).values():
                yield "field with access" if "access" in f else "field without access"
                if "doc" in f:
                    yield "field doc"
        if "constructor" in names:  # an Object.prototype name: must come out as an own key
            yield "constructor"


def _compare(results: dict) -> None:
    assert len(results) == len(VECTORS["cases"]) == 357
    wrong = {
        c["name"]: (results[c["name"]], c["expect"]) for c in VECTORS["cases"] if results[c["name"]] != c["expect"]
    }
    assert not wrong


def test_js_reader_conformance_in_node():
    _compare(json.loads(node(_NODE, str(SDK / "npq.js"), str(RUNNER), str(VECTORS_FILE))))


def test_js_reader_conformance_in_chrome(tmp_path):
    page = tmp_path / "vectors.html"
    # "<" escaped so that no input text can end the inline script
    vectors = json.dumps(VECTORS).replace("<", "\\u003c")
    page.write_text(
        _PAGE.format(npq=(SDK / "npq.js").as_uri(), runner=RUNNER.as_uri(), vectors=vectors), encoding="utf-8"
    )
    out = pre(chrome_dump(page, tmp_path / "profile"), "out")
    assert out.startswith("{"), out[:500]
    _compare(json.loads(out))


def test_js_reader_agrees_with_python_on_broken_inputs(tmp_path):
    """The mutants of test_npq_conformance, from the accepted cases of both formats: whatever Python says of each
    (accepted with a design_id, or the rule) the JavaScript reader says too."""
    rng = random.Random(2)
    seeds = [c["text"] for c in VECTORS["cases"] if "design_id" in c["expect"] and "text" in c and "pad_to" not in c]
    seeds = [s for s in seeds if len(s) < 20000]
    cases = []
    for i in range(1500):
        data = _mutant(rng, rng.choice(seeds))
        cases.append({"name": str(i), "base64": base64.b64encode(data).decode(), "expect": _result(data)})
    file = tmp_path / "mutants.json"
    file.write_text(json.dumps({"cases": cases}), encoding="utf-8")
    results = json.loads(node(_NODE, str(SDK / "npq.js"), str(RUNNER), str(file)))
    wrong = [
        (base64.b64decode(c["base64"]), results[c["name"]], c["expect"])
        for c in cases
        if results[c["name"]] != c["expect"]
    ]
    assert not wrong, wrong[:3]
    assert sum("design_id" in c["expect"] for c in cases) > 20  # some mutants are still read, in both formats


def test_js_description_agrees_with_python(tmp_path):
    """For every input that passes, and those of MINUS_ZERO_INPUTS, npq.description gives what _description gives, IP
    by IP: the same keys, values, types and order. These inputs must show every rule of the description, so the
    comparison keeps covering them when the inputs change."""
    passing = {c["name"]: _contents(c) for c in VECTORS["cases"] if "design_id" in c["expect"]}
    passing |= {name: _minus_zero_input(*how) for name, how in MINUS_ZERO_INPUTS.items()}
    want = {}
    seen: set[str] = set()
    for name, data in passing.items():
        ips = parse_npq(data)["ips"]
        want[name] = {n: _description(n, ip) for n, ip in ips.items()}
        seen.update(_rules(ips), _minus_zero_rules(data))
    assert DESCRIPTION_RULES - seen == set()
    file = tmp_path / "passing.json"
    file.write_text(json.dumps({n: base64.b64encode(d).decode() for n, d in passing.items()}), encoding="utf-8")
    got = json.loads(node(_DESCRIBE, str(SDK / "npq.js"), str(file)))
    assert got.keys() == want.keys()
    # json.dumps tells true from 1 and keeps the order, which == on dicts does not
    wrong = [n for n in want if json.dumps(got[n]) != json.dumps(want[n])]
    assert not wrong, [(n, got[n], want[n]) for n in wrong[:2]]


def test_bundled_base_npq_in_node():
    bundled = ROOT / "src" / "nanopynq" / "data" / "designs" / "tangnano9k-base" / "base.npq"
    out = node(
        "require(process.argv[1]).readNpq(require('fs').readFileSync(process.argv[2]))"
        ".then((d) => console.log(d.design_id, d.link.baudrate))",
        str(SDK / "npq.js"),
        str(bundled),
    )
    assert out.split() == ["0xabf78d8c", "115200"]
