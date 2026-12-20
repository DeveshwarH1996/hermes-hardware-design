#!/usr/bin/env python3
"""Offline smoke tests for the hardware-design plugin (no KiCad required).

Run from the plugin root: python3 tests/smoke_test.py
Uses an isolated temporary Hermes home, so no real gate state is touched.
"""

import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path

_tmp = tempfile.mkdtemp(prefix="hardware-design-test-")
os.environ["HERMES_HOME"] = _tmp
os.environ["HOME"] = _tmp

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import tools  # noqa: E402

failures = []


def check(name, condition):
    print(("PASS " if condition else "FAIL ") + name)
    if not condition:
        failures.append(name)


def make_board(tmp):
    board = tmp / "demo.kicad_pcb"
    board.write_text("(kicad_pcb)\n")
    return board


def test_export_gate(tmp):
    board = make_board(tmp)
    export = "kicad-cli pcb export gerbers demo.kicad_pcb"

    check("non-terminal tools ignored",
          tools.pre_tool_call("read_file", {"path": "x"}) is None)
    check("non-export commands ignored",
          tools.pre_tool_call("terminal", {"command": "ls"}) is None)

    decision = tools.pre_tool_call("terminal", {"command": export, "workdir": str(tmp)})
    check("export without gate needs approval",
          isinstance(decision, dict) and decision.get("action") == "approve")

    result = json.dumps({
        "output": "Found 0 violations\nFound 0 unconnected items\nFound 0 schematic parity issues\n",
        "exit_code": 0,
    })
    tools.post_tool_call(
        "terminal",
        {"command": "kicad-cli pcb drc --schematic-parity demo.kicad_pcb", "workdir": str(tmp)},
        result,
    )
    check("clean DRC recorded", tools.gate_is_fresh(board)[0] is True)
    check("export allowed after clean DRC",
          tools.pre_tool_call("terminal", {"command": export, "workdir": str(tmp)}) is None)

    os.utime(board, (board.stat().st_atime, board.stat().st_mtime + 60))
    decision = tools.pre_tool_call("terminal", {"command": export, "workdir": str(tmp)})
    check("board edit invalidates the gate",
          isinstance(decision, dict) and decision.get("action") == "approve")

    os.environ["KICAD_SKIP_RELEASE_GATE"] = "1"
    check("explicit bypass works",
          tools.pre_tool_call("terminal", {"command": export, "workdir": str(tmp)}) is None)
    del os.environ["KICAD_SKIP_RELEASE_GATE"]

    dirty = json.dumps({"output": "Found 3 violations\n", "exit_code": 0})
    tools.post_tool_call(
        "terminal",
        {"command": "kicad-cli pcb drc --schematic-parity demo.kicad_pcb", "workdir": str(tmp)},
        dirty,
    )
    check("failing DRC is not recorded as clean", tools.gate_is_fresh(board)[0] is False)


def test_package_audit(tmp):
    fab = tmp / "fab"
    fab.mkdir()
    # No board data in this test: the layer position checks need pcbnew.
    real_probe, tools.board_layer_data = tools.board_layer_data, (
        lambda pcb, refs=(): {"error": "no pcbnew in tests", "attempts": []})
    (fab / "README.md").write_text("demo")
    (fab / "board-F_Cu.gbr").write_text("G04 demo*")
    (fab / "board-PTH.drl").write_text(DRILL_PTH)
    (fab / "board-pcbway-bom.csv").write_text("Line#,Qty,Designator,MPN\n1,1,C1,REALPART-1-ND\n")
    (fab / "board-bom-full.csv").write_text("Ref,MPN\nU1,N/A\n")
    (fab / "board-cpl.csv").write_text("Designator,X\nC1,10\n")

    result = tools.verify_package(fab, ["U1"])
    check("package without zip is flagged", any("zip" in p for p in result["problems"]))
    check("N/A is not treated as a placeholder",
          not any("placeholder" in p for p in result["problems"]))

    with zipfile.ZipFile(fab / "package.zip", "w") as z:
        for p in fab.iterdir():
            if p.is_file():
                z.write(p, p.name)
    result = tools.verify_package(fab, ["U1"])
    check("clean package passes", result["pass"] is True)

    (fab / "board-cpl.csv").write_text("Designator,X\nC1,10\nU1,20\n")
    with zipfile.ZipFile(fab / "package.zip", "w") as z:
        for p in fab.iterdir():
            if p.is_file() and p.suffix != ".zip":
                z.write(p, p.name)
    result = tools.verify_package(fab, ["U1"])
    check("excluded ref in CPL is flagged", any("U1" in p for p in result["problems"]))

    (fab / "board-pcbway-bom.csv").write_text("Line#,Qty,Designator,MPN\n1,1,C1,TBD\n")
    result = tools.verify_package(fab, ["U1"])
    check("placeholder MPN is flagged", any("placeholder" in p for p in result["problems"]))
    tools.board_layer_data = real_probe


def test_geometry_probe(tmp):
    calls = []
    payload = json.dumps({"footprints": 4, "tracks": 9, "vias": 2, "via_sizes": [], "zones": []})

    def fake_run(cmd, cwd=None, timeout=300):
        calls.append(cmd)
        return 0, "KiCad notice\n" + payload, ""

    board = tmp / "demo.kicad_pcb"
    real_run, real_tmpdir = tools._run, os.environ.get("TMPDIR")
    shared = tmp / "shared-tmp"
    shared.mkdir()
    os.environ["TMPDIR"] = str(shared)  # the directory the old probe wrote its script into
    tools._run = fake_run
    try:
        result = tools.board_geometry(board)
        check("probe goes on the command line in isolated mode",
              calls == [["/usr/bin/python3", "-I", "-c", tools.PCBNEW_PROBE, str(board)]])
        check("probe output parsed", result["vias"] == 2)
        check("no script written to the shared temp directory", not any(shared.iterdir()))
    finally:
        tools._run = real_run
        if real_tmpdir is None:
            os.environ.pop("TMPDIR", None)
        else:
            os.environ["TMPDIR"] = real_tmpdir

    def failing_run(cmd, cwd=None, timeout=300):
        calls.append(cmd)
        return 1, "", "No module named 'pcbnew'"

    calls.clear()
    tools._run = failing_run
    try:
        result = tools.board_geometry(board)
    finally:
        tools._run = real_run
    check("both interpreters are tried, each in isolated mode",
          [c[:4] for c in calls] == [["/usr/bin/python3", "-I", "-c", tools.PCBNEW_PROBE],
                                     ["python3", "-I", "-c", tools.PCBNEW_PROBE]])
    check("the failure names each interpreter tried and why it failed",
          result["error"].startswith("pcbnew probe unavailable")
          and [a["python"] for a in result["attempts"]] == ["/usr/bin/python3", "python3"]
          and all("No module named 'pcbnew'" in a["stderr"] for a in result["attempts"]))
    check("a missing module gets a hint about isolated mode", "PYTHONPATH" in result["hint"])

    def missing_interpreter(cmd, cwd=None, timeout=300):
        raise FileNotFoundError(2, "No such file or directory", cmd[0])

    tools._run = missing_interpreter
    try:
        result = tools.board_geometry(board)
    finally:
        tools._run = real_run
    check("a missing interpreter is reported instead of hidden",
          "FileNotFoundError" in result["attempts"][0]["error"] and "hint" not in result)


FAKE_PCBNEW_MARKER = "FAKE_PCBNEW_IMPORTED"


def test_probe_isolation(tmp):
    """Run a real interpreter with a fake pcbnew.py planted nearby: isolated
    mode must not import it. A control run without -I must import it, which
    proves the check can fail."""
    fake_dir = tmp / "fake-pcbnew"
    fake_dir.mkdir()
    (fake_dir / "pcbnew.py").write_text(f"print({FAKE_PCBNEW_MARKER!r})\nraise SystemExit(7)\n")
    board = fake_dir / "demo.kicad_pcb"
    board.write_text("(kicad_pcb)\n")
    seen = []
    real_run = tools._run

    def recording_run(cmd, cwd=None, timeout=300):
        out = real_run(cmd, cwd=cwd, timeout=timeout)
        seen.append((cmd, out))
        return out

    real_cwd, real_path = os.getcwd(), os.environ.get("PYTHONPATH")
    tools._run = recording_run
    try:
        for placement in ("working directory", "PYTHONPATH"):
            os.environ.pop("PYTHONPATH", None)
            os.chdir(fake_dir if placement == "working directory" else tmp)
            if placement == "PYTHONPATH":
                os.environ["PYTHONPATH"] = str(fake_dir)
            seen.clear()
            tools.board_geometry(board, pythons=[sys.executable])
            probe = [out for cmd, out in seen if cmd[1:3] == ["-I", "-c"]]
            text = "".join(stdout + err for _code, stdout, err in probe)
            check(f"isolated mode ignores a fake pcbnew.py on the {placement}",
                  len(probe) == 1 and FAKE_PCBNEW_MARKER not in text)
            if placement == "working directory":
                check("no bytecode cache written for the fake pcbnew.py",
                      not (fake_dir / "__pycache__").exists())
            code, stdout, _stderr = real_run(
                [sys.executable, "-c", tools.PCBNEW_PROBE, str(board)], timeout=120)
            check(f"control: without -I the fake pcbnew.py on the {placement} is imported",
                  code == 7 and FAKE_PCBNEW_MARKER in stdout)
    finally:
        os.chdir(real_cwd)
        tools._run = real_run
        if real_path is None:
            os.environ.pop("PYTHONPATH", None)
        else:
            os.environ["PYTHONPATH"] = real_path


FAKE_BOARD = {
    "pads": [
        {"ref": "U1", "pad": "1", "x": 15, "y": 20, "w": 1, "h": 1, "rot": 0, "attr": "smd", "layer": "F.Cu"},
        {"ref": "U1", "pad": "2", "x": 25, "y": 20, "w": 1, "h": 1, "rot": 0, "attr": "smd", "layer": "F.Cu"},
        {"ref": "J1", "pad": "1", "x": 10, "y": 20, "w": 1, "h": 1, "rot": 0, "attr": "smd", "layer": "F.Cu"},
        {"ref": "J1", "pad": "2", "x": 35, "y": 20, "w": 1, "h": 1, "rot": 0, "attr": "smd", "layer": "F.Cu"},
        {"ref": "MH1", "pad": "", "x": 1, "y": 1, "w": 3.2, "h": 3.2, "rot": 0, "attr": "np_thru_hole", "layer": None},
    ],
    "vias": [
        {"x": 30, "y": 30, "size": 0.6, "drill": 0.3, "mask_sides": ["front", "back"]},
        {"x": 5, "y": 5, "size": 0.6, "drill": 0.4, "mask_sides": ["front", "back"]},
    ],
    "courtyards": {"U1": [14, 19, 31, 31], "J1": [9, 19, 36, 21]},
}

DRILL_PTH = """M48
; DRILL file {KiCad 9.0.9} date 2026-01-01T00:00:00-0500
; FORMAT={-:-/ absolute / metric / decimal}
; #@! TF.FileFunction,Plated,1,2,PTH
FMAT,2
METRIC
; #@! TA.AperFunction,Plated,PTH,ViaDrill
T1C0.300
; #@! TA.AperFunction,Plated,PTH,ComponentDrill
T2C1.000
%
G90
G05
T1
X10.000Y-5.000
X12.500Y-5.000
T2
X20.000Y-10.000
X20.000Y-12.000G85X22.000Y-12.000
M30
"""

# The first flash follows an attribute block directly: a parser that splits on
# "*" alone loses that flash.
PASTE_GERBER = """%TF.FileFunction,Paste,Top*%
%FSLAX46Y46*%
%MOMM*%
%ADD10C,1.000*%
%ADD11R,1.500X0.900*%
%TO.C,J1*%
D10*
X10000000Y-20000000D03*
%TO.C,U1*%
D10*
X15000000Y-20000000D03*
D11*
X20000000Y-25000000D03*
%LPC*%
D10*
X30000000Y-30000000D03*
X30000000Y-30000000D01*
M02*
"""

MASK_GERBER = """%TF.FileFunction,Soldermask,Top*%
%FSLAX46Y46*%
%MOMM*%
%ADD10C,0.600*%
D10*
X30000000Y-30000000D03*
M02*
"""


def test_layer_parsers():
    layer = tools.fab_layers
    drill = layer.parse_drill(DRILL_PTH)
    check("drill file parses with units, plating and holes",
          drill["parsed"] and drill["units"] == "mm" and drill["plated"] is True
          and drill["holes"] == 3 and drill["slots"] == 1)
    check("drill tools carry size, function and hit count",
          [(t["diameter_mm"], t["function"], t["hits"], t["slots"]) for t in drill["tools"]]
          == [(0.3, "ViaDrill", 2, 0), (1.0, "ComponentDrill", 1, 1)])
    check("drill with no units is reported, not guessed",
          layer.parse_drill("M48\nT1C0.900\n%\nT1\nX1.0Y1.0\n")["reason"].startswith("the header"))
    check("drill with unclear zero handling is reported, not guessed",
          "zeros" in layer.parse_drill("M48\n;FILE_FORMAT=2:4\nMETRIC\nT1C0900\n%\nT1\nX1000Y1000\n")["reason"])
    check("drill with omitted zeros but no digit count is reported, not guessed",
          layer.parse_drill("M48\n; FORMAT={-:-/ absolute / metric / suppress leading zeros}\nMETRIC\nT1C0.900\n%\nT1\nX1000Y1000\n")
          ["reason"].startswith("coordinates omit zeros"))
    check("zero suppression: leading", abs(layer._scaled_number("1000", 25.4, "leading", 2, 4) - 2.54) < 1e-9)
    check("zero suppression: trailing", abs(layer._scaled_number("1000", 25.4, "trailing", 2, 4) - 254.0) < 1e-9)

    paste = layer.parse_gerber(PASTE_GERBER)
    dark = [f for f in paste["flashes"] if not f["clear"]]
    check("Gerber parses with file function and units",
          paste["parsed"] and (paste["file_function"], paste["side"], paste["units"]) == ("paste", "top", "mm"))
    check("first flash after an attribute block is not lost", len(paste["flashes"]) == 4)
    check("flash coordinates are millimetres",
          [(f["x"], f["y"]) for f in dark] == [(10.0, -20.0), (15.0, -20.0), (20.0, -25.0)])
    check("clear-polarity flash is marked and draws are counted",
          [f["clear"] for f in paste["flashes"]] == [False, False, False, True] and paste["draws"] == 1)
    check("aperture sizes are read from primitives",
          paste["apertures"][10]["size_mm"] == [1.0, 1.0] and paste["apertures"][11]["size_mm"] == [1.5, 0.9])
    check("Gerber without units is reported, not guessed",
          "units" in layer.parse_gerber("%TF.FileFunction,Paste,Top*%\nD03*\n")["reason"])
    check("layer role comes from the file function",
          layer.layer_role("x.gbr", paste) == "paste_front"
          and layer.layer_role("x.gbr", layer.parse_gerber(MASK_GERBER)) == "mask_front")
    check("layer role falls back to the file name",
          layer.layer_role("board-B_Paste.gbr", {"file_function": "", "side": ""}) == "paste_back"
          and layer.layer_role("board-F_Cu.gbr", {"file_function": "", "side": ""}) is None)


def make_layer_fab(tmp, drill_text=DRILL_PTH):
    fab = tmp / "layer-fab"
    fab.mkdir()
    (fab / "README.md").write_text("demo")
    (fab / "board-PTH.drl").write_text(drill_text)
    (fab / "board-F_Paste.gbr").write_text(PASTE_GERBER)
    (fab / "board-F_Mask.gbr").write_text(MASK_GERBER)
    (fab / "board-F_Cu.gbr").write_text("G04 copper layer is not audited*%\nM02*\n")
    return fab


def test_layer_audit():
    layer = tools.fab_layers
    tmp = Path(_tmp) / f"layer-audit-{len(failures)}"
    tmp.mkdir()
    fab = make_layer_fab(tmp)
    names = sorted(p.name for p in fab.iterdir())

    plain = layer.audit_layers(fab, names)
    check("without board data the layers are still measured",
          plain["drills"]["holes_plated"] == 3 and plain["drills"]["via_drill_sizes_mm"] == [0.3]
          and plain["paste_layers"]["paste_front"]["flashes"] == 3
          and plain["mask_layers"]["mask_front"]["flashes"] == 1)
    check("without board data the position checks are said to be skipped",
          plain["via_tenting"]["checked"] is False
          and any("board data unavailable" in n for n in plain["notes"]))
    check("copper layers are ignored", plain["problems"] == [])

    full = layer.audit_layers(fab, names, ["U1"], ["J1"], FAKE_BOARD)
    problems = "\n".join(full["problems"])
    check("paste under a hand-soldered module is flagged",
          "paste aperture under hand-soldered module U1 pad 1" in problems)
    check("missing paste on a pin-in-paste connector is flagged",
          "board-F_Paste.gbr: no paste aperture under connector J1 pad 2" in problems)
    check("exposed via under a hand-soldered module is flagged",
          "exposed via under hand-soldered module U1 at (30, 30) mm" in problems)
    check("via drill with no matching drill tool is flagged",
          "board has vias drilled 0.4 mm but no plated drill tool of that size" in problems)
    check("only the four expected findings appear", len(full["problems"]) == 4)
    tenting = full["via_tenting"]
    check("tenting counts vias and exposed vias",
          tenting["checked"] and tenting["vias"] == 2 and tenting["vias_exposed"] == 1
          and tenting["vias_exposed_front"] == 1 and tenting["vias_exposed_back"] == 0)
    check("a missing mask side is said to be unchecked",
          any("no back solder-mask layer in the package" in n for n in full["notes"]))
    check("KiCad's negated Y in outputs is detected", tenting["y_is_negated_in_outputs"] is True)
    check("the tented via is not reported as exposed",
          "(5, 5)" not in tenting["exposed_via_positions"] and "(30, 30)" in tenting["exposed_via_positions"])

    clean = layer.audit_layers(fab, names, [], [], dict(FAKE_BOARD, vias=[FAKE_BOARD["vias"][0]]))
    check("nothing to flag when the modules and drill sizes match", clean["problems"] == [])
    (fab / "board-B_Mask.gbr").write_text(MASK_GERBER.replace("Soldermask,Top", "Soldermask,Bot"))
    both = layer.audit_layers(fab, sorted(p.name for p in fab.iterdir()), ["U1"], [], FAKE_BOARD)
    check("tenting is checked on each side that has a mask layer",
          both["via_tenting"]["vias_exposed_back"] == 1
          and not any("no back solder-mask layer" in n for n in both["notes"]))

    (fab / "board-B_Paste.gbr").write_text("%TF.FileFunction,Paste,Bot*%\nD03*\n")
    broken = layer.audit_layers(fab, sorted(p.name for p in fab.iterdir()))
    check("an unparsable paste layer is reported with the reason",
          any("board-B_Paste.gbr: Gerber not parsed" in p for p in broken["problems"]))
    (fab / "board-NPTH.drl").write_text(DRILL_PTH)
    mixed = layer.audit_layers(fab, sorted(p.name for p in fab.iterdir()))
    check("file name and header disagreeing on plating is flagged",
          any("board-NPTH.drl: the file name says non-plated" in p for p in mixed["problems"]))


def test_package_with_layers(tmp):
    fab = tmp / "layer-fab-pkg"
    fab.mkdir()
    (fab / "README.md").write_text("demo")
    (fab / "board-PTH.drl").write_text(DRILL_PTH)
    (fab / "board-F_Paste.gbr").write_text(PASTE_GERBER)
    (fab / "board-F_Mask.gbr").write_text(MASK_GERBER)
    board = tmp / "demo.kicad_pcb"
    board.write_text("(kicad_pcb)\n")
    real_probe = tools.board_layer_data
    tools.board_layer_data = lambda pcb, refs=(): dict(FAKE_BOARD)
    try:
        result = tools.verify_package(fab, ["U1"], ["J1"])
    finally:
        tools.board_layer_data = real_probe
    check("package audit finds the board next to the fab directory",
          result["board"]["file"] == str(board))
    check("package audit runs the position checks when the board can be read",
          result["layers"]["via_tenting"]["checked"] is True)
    check("layer findings reach the package problems",
          any("hand-soldered module U1" in p for p in result["problems"]) and result["pass"] is False)

    tools.board_layer_data = lambda pcb, refs=(): {"error": "no pcbnew here", "attempts": []}
    try:
        result = tools.verify_package(fab, [], [], board=board)
    finally:
        tools.board_layer_data = real_probe
    check("missing pcbnew is reported and does not invent findings",
          result["board"]["error"] == "no pcbnew here" and result["layers"]["via_tenting"]["checked"] is False
          and not any(("module" in p or "connector" in p or "drill tool" in p) for p in result["problems"]))


def main():
    tmp = Path(_tmp)
    test_export_gate(tmp)
    test_package_audit(tmp)
    test_geometry_probe(tmp)
    test_probe_isolation(tmp)
    test_layer_parsers()
    test_layer_audit()
    test_package_with_layers(tmp)
    print()
    if failures:
        print(f"{len(failures)} test(s) failed: {failures}")
        return 1
    print("All smoke tests passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
