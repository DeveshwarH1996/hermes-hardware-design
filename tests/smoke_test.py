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
        result = tools.board_geometry(board, pythons=["/usr/bin/python3", "python3"], bindings="")
        check("probe goes on the command line in isolated mode",
              calls == [["/usr/bin/python3", "-I", "-c", tools.PCBNEW_PROBE, str(board), "", ""]])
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
        result = tools.board_geometry(board, pythons=["/usr/bin/python3", "python3"], bindings="")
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
        {"ref": "U1", "pad": "1", "side": "front", "x": 15, "y": 20, "w": 1, "h": 1, "rot": 0,
         "attr": "smd", "layer": "F.Cu"},
        {"ref": "U1", "pad": "2", "side": "front", "x": 25, "y": 20, "w": 1, "h": 1, "rot": 0,
         "attr": "smd", "layer": "F.Cu"},
        {"ref": "J1", "pad": "1", "side": "front", "x": 10, "y": 20, "w": 1, "h": 1, "rot": 0,
         "attr": "smd", "layer": "F.Cu"},
        # A through-hole pad: pin-in-paste connectors are through-hole.
        {"ref": "J1", "pad": "2", "side": "front", "x": 35, "y": 20, "w": 2, "h": 2, "rot": 0,
         "attr": "thru_hole", "layer": None},
        {"ref": "MH1", "pad": "", "side": "front", "x": 1, "y": 1, "w": 3.2, "h": 3.2, "rot": 0,
         "attr": "np_thru_hole", "layer": None},
    ],
    "vias": [
        {"x": 30, "y": 30, "size": 0.6, "drill": 0.3, "mask_sides": ["front", "back"],
         "inside": ["U1"], "in_pads": []},
        {"x": 5, "y": 5, "size": 0.6, "drill": 0.4, "mask_sides": ["front", "back"], "inside": [], "in_pads": []},
    ],
    "courtyard_errors": {},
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

# A plated and a non-plated tool in one file, as written when the two drill
# files are merged.
DRILL_MERGED = """M48
; DRILL file {KiCad 9.0.9} date 2026-01-01T00:00:00-0500
; FORMAT={-:-/ absolute / metric / decimal}
; #@! TF.FileFunction,MixedPlating,1,2,PTH
METRIC
; #@! TA.AperFunction,Plated,PTH,ViaDrill
T1C0.300
; #@! TA.AperFunction,NonPlated,NPTH,ComponentDrill
T2C3.200
%
G90
G05
T1
X10.000Y-5.000
T2
X1.0Y1.0
M30
"""

# The first flash follows an attribute block directly: a parser that splits on
# "*" alone loses that flash.
PASTE_GERBER = """%TF.FileFunction,Paste,Top*%
%FSLAX46Y46*%
%MOMM*%
%ADD10C,1.000*%
%ADD11R,1.500X0.900*%
%ADD12FreePoly0,0.000000*%
%ADD13RoundRect,0.200000X-0.200000X-0.275000X0.200000X-0.275000X0.200000X0.275000X-0.200000X0.275000X0*%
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
    check("drill tools carry size, function, plating and hit count",
          [(t["diameter_mm"], t["function"], t["plated"], t["hits"], t["slots"]) for t in drill["tools"]]
          == [(0.3, "ViaDrill", True, 2, 0), (1.0, "ComponentDrill", True, 1, 1)])
    merged = layer.parse_drill(DRILL_MERGED)
    check("a merged drill file takes plating from each tool",
          merged["parsed"] and merged["plated"] is None
          and [(t["diameter_mm"], t["plated"], t["hits"]) for t in merged["tools"]]
          == [(0.3, True, 1), (3.2, False, 1)])
    unmarked = layer.parse_drill("M48\nMETRIC\nT1C0.900\n%\nT1\nX1.0Y1.0\n")
    check("plating stays unknown when nothing marks it", unmarked["parsed"] and unmarked["plated"] is None
          and unmarked["tools"][0]["plated"] is None)
    check("drill with no units is reported, not guessed",
          layer.parse_drill("M48\nT1C0.900\n%\nT1\nX1.0Y1.0\n")["reason"].startswith("the header"))
    check("drill with unclear zero handling is reported, not guessed",
          "zeros" in layer.parse_drill("M48\n;FILE_FORMAT=2:4\nMETRIC\nT1C0900\n%\nT1\nX1000Y1000\n")["reason"])
    check("drill with omitted zeros but no digit count is reported, not guessed",
          layer.parse_drill("M48\n; FORMAT={-:-/ absolute / metric / suppress leading zeros}\nMETRIC\nT1C0.900\n%\nT1\nX1000Y1000\n")
          ["reason"].startswith("coordinates omit zeros"))
    check("drill header may end with M95",
          layer.parse_drill("M48\n; #@! TF.FileFunction,NonPlated,1,2,NPTH\nINCH,LZ\nT1C.0350\nM95\nT1\nX1.1Y1.1\n")
          ["holes"] == 1)
    routed = layer.parse_drill("M48\n; DRILL file {KiCad 9.0.9}\n; FORMAT={-:-/ absolute / metric / decimal}\n"
                              "; #@! TF.FileFunction,Plated,1,2,PTH\nMETRIC\nT1C1.000\n%\nG90\nT1\n"
                              "G00X10.0Y-5.0\nM15\nG01X22.0Y-5.0\nM16\nG05\nT1\nX3.0Y4.0\nM30\n")
    check("route-mode slots are counted and their moves are not holes",
          routed["parsed"] and routed["holes"] == 1 and routed["slots"] == 1)
    modal = layer.parse_drill("M48\n; FORMAT={-:-/ absolute / metric / decimal}\nMETRIC\nT1C1.000\n%\n"
                              "T1\nX10.000Y-5.000\nX12.500\nY-6.500\nM30\n")
    check("a coordinate left out repeats the previous one", modal["parsed"] and modal["holes"] == 3)
    check("a line that is not understood makes the count untrusted",
          "not understood" in layer.parse_drill("M48\nMETRIC\nT1C1.000\n%\nT1\nX1.0Y1.0\nXYZ\n")["reason"])
    check("a hole before any tool is chosen is not dropped silently",
          "not understood" in layer.parse_drill("M48\nMETRIC\nT1C1.000\n%\nX1.0Y1.0\nM30\n")["reason"])
    check("feed and speed before the size in a tool line",
          layer.parse_drill("M48\nMETRIC\nT01F00S00C1.200\n%\nT01\nX1.0Y1.0\n")["tools"][0]["diameter_mm"] == 1.2)
    check("a tool size that is not a number is reported",
          "not a number" in layer.parse_drill("M48\n; FORMAT={-:-/ absolute / metric / decimal}\nMETRIC\nT1C1.2.3\n%\n")["reason"])
    check("zero suppression: leading", abs(layer._scaled_number("1000", 25.4, "leading", 2, 4) - 2.54) < 1e-9)
    check("zero suppression: trailing", abs(layer._scaled_number("1000", 25.4, "trailing", 2, 4) - 254.0) < 1e-9)
    check("a zero coordinate is valid", layer._scaled_number("0", 25.4, "leading", 2, 4) == 0.0)

    paste = layer.parse_gerber(PASTE_GERBER)
    dark = [f for f in paste["flashes"] if not f["clear"]]
    check("Gerber parses with file function and units",
          paste["parsed"] and (paste["file_function"], paste["side"], paste["units"]) == ("paste", "top", "mm"))
    check("first flash after an attribute block is not lost", len(paste["flashes"]) == 4)
    check("flash coordinates are millimetres",
          [(f["x"], f["y"]) for f in dark] == [(10.0, -20.0), (15.0, -20.0), (20.0, -25.0)])
    check("clear-polarity flash is marked and draws are counted",
          [f["clear"] for f in paste["flashes"]] == [False, False, False, True] and paste["draws"] == 1)
    check("aperture sizes come from the primitives",
          paste["apertures"][10]["size_mm"] == [1.0, 1.0] and paste["apertures"][11]["size_mm"] == [1.5, 0.9])
    check("KiCad's RoundRect macro is measured from its corners",
          paste["apertures"][13]["size_mm"] == [0.8, 0.95])
    check("other macros are reported as unmeasured, not guessed",
          paste["apertures"][12]["shape"] == "FreePoly0" and paste["apertures"][12]["size_mm"] is None)
    zero = layer.parse_gerber("%MOMM*%\n%FSLAX46Y46*%\n%ADD10C,1.000*%\nD10*\nX0Y0D03*\nM02*\n")
    check("a zero coordinate does not make a layer unparsable", zero["parsed"] and zero["flashes"][0]["x"] == 0.0)
    old = layer.parse_gerber("%MOMM*%\n%FSLAX46Y46*%\n%ADD10C,1.000*%\n%LPC*%\nG54D10*\nX1000000Y0D03*\n"
                             "X2000000Y0D03*\n%LPD*%\nX3000000Y0D03*\nM02*\n")
    check("old-style G54 selects and modal polarity",
          [f["clear"] for f in old["flashes"]] == [True, True, False])
    check("incremental coordinates are reported as unsupported",
          "incremental" in layer.parse_gerber("%MOMM*%\n%FSLIX46Y46*%\nD10*\nM02*\n")["reason"])
    regions = layer.parse_gerber("%MOMM*%\n%FSLAX46Y46*%\n%TF.FileFunction,Soldermask,Top*%\nG36*\nX10000000Y10000000D02*\nM02*\n")
    check("regions are reported as unsupported", regions["parsed"] and regions["unsupported"] == ["regions (G36)"])
    check("Gerber without units is reported, not guessed",
          "units" in layer.parse_gerber("%TF.FileFunction,Paste,Top*%\nD03*\n")["reason"])
    check("layer role comes from the file function",
          layer.layer_role("x.gbr", paste) == "paste_front"
          and layer.layer_role("x.gbr", layer.parse_gerber(MASK_GERBER)) == "mask_front")
    check("layer role falls back to the file name",
          layer.layer_role("board-B_Paste.gbr", {"file_function": "", "side": ""}) == "paste_back"
          and layer.layer_role("board-F_Cu.gbr", {"file_function": "", "side": ""}) is None)
    check("a rotated pad uses its bounding box at any angle",
          layer._pad_rect({"x": 0, "y": 0, "w": 2, "h": 1, "rot": 90})["x2"] == 0.5
          and layer._pad_rect({"x": 0, "y": 0, "w": 2, "h": 1, "rot": 90})["y2"] == 1.0)


def make_layer_fab(tmp):
    fab = tmp / "layer-fab"
    fab.mkdir(parents=True)
    (fab / "README.md").write_text("demo")
    (fab / "board-PTH.drl").write_text(DRILL_PTH)
    (fab / "board-F_Paste.gbr").write_text(PASTE_GERBER)
    (fab / "board-F_Mask.gbr").write_text(MASK_GERBER)
    (fab / "board-F_Cu.gbr").write_text("G04 copper layer is not audited*%\nM02*\n")
    return fab


def names_of(fab):
    return sorted(p.name for p in fab.iterdir())


def test_layer_audit(tmp):
    layer = tools.fab_layers
    tmp = tmp / f"layer-audit-{len(failures)}"
    tmp.mkdir()
    fab = make_layer_fab(tmp)

    plain = layer.audit_layers(fab, names_of(fab))
    check("without board data the layers are still measured",
          plain["drills"]["holes_plated"] == 3 and plain["drills"]["via_drill_sizes_mm"] == [0.3]
          and plain["paste_layers"]["paste_front"]["flashes"] == 3
          and plain["mask_layers"]["mask_front"]["flashes"] == 1)
    check("without board data the position checks are said to be skipped",
          plain["via_tenting"]["checked"] is False and plain["via_tenting"]["reason"] == "board data unavailable"
          and plain["not_checked"] == [{"check": "paste and via positions",
                                        "reason": "board data unavailable (pass the board file and a Python with pcbnew)"}])
    check("smallest paste aperture uses the smaller side of each aperture",
          plain["paste_layers"]["paste_front"]["smallest_aperture_mm"] == 0.9
          and plain["paste_layers"]["paste_front"]["apertures_with_unknown_size"] == 1)
    check("copper layers are ignored and nothing is invented",
          plain["problems"] == [] and plain["warnings"] == [])

    full = layer.audit_layers(fab, names_of(fab), ["U1"], ["J1"], [], FAKE_BOARD)
    problems = "\n".join(full["problems"])
    warnings = "\n".join(full["warnings"])
    check("missing paste on a pin-in-paste connector is a problem, through-hole pads included",
          "board-F_Paste.gbr: no paste aperture under connector J1 pad 2" in problems)
    check("via drill with no matching drill tool is a problem",
          "board has vias drilled 0.4 mm but no plated drill tool of that size" in problems)
    check("only the two rule problems appear", len(full["problems"]) == 2)
    check("paste under an excluded module is a warning, not a failure",
          "paste aperture under module U1 on pad 1" in warnings)
    check("exposed via under an excluded module is a warning",
          "exposed via under module U1 at (30, 30) mm on the front side" in warnings)
    check("a via inside a module's own pad is not reported under it",
          not any("(15, 20)" in w for w in full["warnings"]))

    enforced = layer.audit_layers(fab, names_of(fab), ["U1"], ["J1"], ["U1"], FAKE_BOARD)
    check("paste under a module that must have none is a problem",
          "paste aperture under module U1 on pad 1" in "\n".join(enforced["problems"])
          and "paste aperture under module U1" not in "\n".join(enforced["warnings"]))

    tenting = full["via_tenting"]
    check("tenting counts vias and exposed vias",
          tenting["checked"] and tenting["vias"] == 2 and tenting["vias_exposed"] == 1
          and tenting["vias_exposed_front"] == 1 and tenting["vias_exposed_back"] == 0)
    check("the tented via is not reported as exposed",
          "(5, 5)" not in tenting["exposed_via_positions"] and "(30, 30)" in tenting["exposed_via_positions"])
    check("KiCad's negated Y in outputs is detected", tenting["y_is_negated_in_outputs"] is True)
    check("a missing mask side is listed as not checked",
          any(n["check"] == "via tenting on the back side" and n["reason"] == "no back solder-mask layer in the package"
              for n in full["not_checked"]))

    clean = layer.audit_layers(fab, names_of(fab), [], [], [], dict(FAKE_BOARD, vias=[FAKE_BOARD["vias"][0]]))
    check("nothing to flag when the modules and drill sizes match",
          clean["problems"] == [] and clean["warnings"] == [])

    (fab / "board-B_Mask.gbr").write_text(MASK_GERBER.replace("Soldermask,Top", "Soldermask,Bot"))
    both = layer.audit_layers(fab, names_of(fab), ["U1"], [], [], FAKE_BOARD)
    check("tenting is checked on each side that has a mask layer",
          both["via_tenting"]["vias_exposed_back"] == 1
          and not any(n["check"] == "via tenting on the back side" for n in both["not_checked"]))

    (fab / "board-B_Paste.gbr").write_text("%TF.FileFunction,Paste,Bot*%\nD03*\n")
    broken = layer.audit_layers(fab, names_of(fab), [], [], [], FAKE_BOARD)
    check("a file the parser cannot read is listed as not checked, not as a defect",
          not any(("Paste" in p or "parsed" in p) for p in broken["problems"])
          and any(n["file"] == "board-B_Paste.gbr" and "units" in n["reason"] for n in broken["not_checked"]))

    (fab / "board-NPTH.drl").write_text(DRILL_PTH)
    mixed = layer.audit_layers(fab, names_of(fab), [], [], [], dict(FAKE_BOARD, vias=[]))
    check("file name and header disagreeing on plating is a note",
          any("board-NPTH.drl: the file name says non-plated" in n for n in mixed["notes"]) and mixed["problems"] == [])

    (fab / "board-NPTH.drl").unlink()
    (fab / "board-DRILL.drl").write_text(DRILL_MERGED)
    (fab / "board-PTH.drl").unlink()
    merged = layer.audit_layers(fab, names_of(fab), [], [], [],
                                dict(FAKE_BOARD, vias=[FAKE_BOARD["vias"][0]]))
    check("a merged drill file is compared by its plated tools only",
          merged["problems"] == [] and merged["drills"]["holes_plated"] == 1
          and merged["drills"]["holes_non_plated"] == 1)
    unmarked_board = dict(FAKE_BOARD, pads=[], vias=[])
    unmarked_board["vias"] = [dict(FAKE_BOARD["vias"][0], inside=[], in_pads=[])]
    (fab / "board-DRILL.drl").write_text("M48\nMETRIC\nT1C0.300\n%\nT1\nX1.0Y1.0\n")
    unknown = layer.audit_layers(fab, names_of(fab), [], [], [], unmarked_board)
    check("no comparison when no drill tool is marked plated",
          unknown["problems"] == [] and any("no drill tool is marked plated" in n for n in unknown["notes"]))

    fab2 = make_layer_fab(tmp.parent / f"layer-fab-shifted-{len(failures)}")
    shifted = layer.audit_layers(fab2, names_of(fab2), ["U1"], ["J1"], [],
                                 dict(FAKE_BOARD, pads=[dict(p, x=p["x"] + 100, y=p["y"] + 100) for p in FAKE_BOARD["pads"]],
                                      vias=[]))
    check("apertures that do not line up with the board skip the position checks",
          shifted["via_tenting"]["checked"] is False and shifted["problems"] == [] and shifted["warnings"] == []
          and any("line up with a board position" in n for n in shifted["notes"]))

    one_hit = dict(FAKE_BOARD)
    one_hit["pads"] = [dict(p, x=p["x"] + 100, y=p["y"] + 100) for p in FAKE_BOARD["pads"]]
    # One pad moved back by chance: 1 of 4 apertures lines up.
    one_hit["pads"][2]["x"], one_hit["pads"][2]["y"] = 10, 20
    chance = layer.audit_layers(fab, names_of(fab), ["U1"], ["J1"], [], dict(one_hit, vias=[]))
    check("a single coincidental match does not start the position checks",
          chance["via_tenting"]["apertures_aligned"] == 1 and chance["via_tenting"]["checked"] is False
          and chance["problems"] == [])

    absent = layer.audit_layers(fab, names_of(fab), [], ["J9"], [], FAKE_BOARD)
    check("a listed reference that is not on the board is noted",
          absent["problems"] == [] and any("J9 is listed for pin-in-paste but has no pad" in n for n in absent["notes"]))
    in_pad = dict(FAKE_BOARD)
    in_pad["vias"] = [dict(FAKE_BOARD["vias"][0], inside=["U1"], in_pads=["U1"]), FAKE_BOARD["vias"][1]]
    hidden = layer.audit_layers(fab, names_of(fab), ["U1"], [], [], in_pad)
    check("a via in a module's own pad is not reported as exposed under it",
          not any("exposed via under module" in w for w in hidden["warnings"]))
    twice = dict(FAKE_BOARD)
    twice["pads"] = [p for p in FAKE_BOARD["pads"] if not (p["ref"] == "J1" and p["pad"] == "1")]
    twice["pads"] += [{"ref": "J1", "pad": "S1", "side": "front", "x": 10, "y": 20, "w": 1, "h": 1, "rot": 0,
                       "attr": "smd", "layer": "F.Cu"},
                      {"ref": "J1", "pad": "S1", "side": "front", "x": 40, "y": 20, "w": 1, "h": 1, "rot": 0,
                       "attr": "smd", "layer": "F.Cu"}]
    same_number = layer.audit_layers(fab, names_of(fab), [], ["J1"], [], twice)
    check("pads that share a number are each checked and named by position",
          "no paste aperture under connector J1 pad at position 5" in "\n".join(same_number["problems"])
          and "position 4" not in "\n".join(same_number["problems"]))

    one_via = dict(FAKE_BOARD, vias=[FAKE_BOARD["vias"][0]])
    fab3 = make_layer_fab(tmp.parent / f"layer-fab-unsupported-{len(failures)}")
    (fab3 / "board-F_Paste.gbr").write_text("%TF.FileFunction,Paste,Top*%\n%FSLAX46Y46*%\n%MOMM*%\nG36*\nX10Y10D02*\nM02*\n")
    regions = layer.audit_layers(fab3, names_of(fab3), [], ["J1"], [], one_via)
    check("a paste layer the audit cannot measure is not a missing paste",
          regions["problems"] == []
          and any(n["check"] == "paste under connector J1 on the front side" and "regions" in n["reason"]
                  for n in regions["not_checked"]))
    (fab3 / "board-F_Paste.gbr").write_text("%TF.FileFunction,Paste,Top*%\nD03*\n")
    unreadable = layer.audit_layers(fab3, names_of(fab3), [], ["J1"], [], one_via)
    check("an unreadable paste layer is not a missing paste",
          unreadable["problems"] == []
          and any(n["check"] == "paste under connector J1 on the front side" and "could not be read" in n["reason"]
                  for n in unreadable["not_checked"]))
    (fab3 / "board-F_Paste.gbr").unlink()
    absent = layer.audit_layers(fab3, names_of(fab3), [], ["J1"], [], one_via)
    check("a package with no front paste layer fails a pin-in-paste connector",
          "no front paste layer in the package: no paste aperture under connector J1 pad 1"
          in "\n".join(absent["problems"]))
    fab4 = make_layer_fab(tmp.parent / f"layer-fab-nolayers-{len(failures)}")
    for name in ("board-F_Paste.gbr", "board-F_Mask.gbr"):
        (fab4 / name).unlink()
    bare = layer.audit_layers(fab4, names_of(fab4), [], ["J1"], ["U1"], one_via)
    check("with board data but no readable paste or mask layer nothing is assumed",
          bare["problems"] == [] and bare["warnings"] == []
          and any(n["check"] == "paste and via positions" and "no paste or solder-mask layer" in n["reason"]
                  for n in bare["not_checked"]))

    only_rule = layer.audit_layers(fab, names_of(fab), [], [], ["U1", "U9"], one_via)
    check("a no-paste module that is not on the board is noted and the others still run",
          "paste aperture under module U1 on pad 1" in "\n".join(only_rule["problems"])
          and any("U9 is listed in no_paste_refs but is not on the board" in n for n in only_rule["notes"]))
    warned = layer.audit_layers(fab, names_of(fab), [], [], ["U1"], one_via)
    check("an exposed via under a no-paste module is a warning",
          "exposed via under module U1" in "\n".join(warned["warnings"]))
    broken_yard = dict(one_via, courtyard_errors={"U1": "the footprint has no courtyard shape"})
    yard = layer.audit_layers(fab, names_of(fab), ["U1"], [], [], broken_yard)
    check("a courtyard that cannot be read is listed as not checked",
          any(n["check"] == "exposed vias under U1" for n in yard["not_checked"]))
    pin_only = layer.audit_layers(fab, names_of(fab), [], ["J1"], [], broken_yard)
    check("a courtyard that matters only for pin-in-paste does not mark the audit incomplete",
          not any("exposed vias under" in n["check"] for n in pin_only["not_checked"]))

    fab5 = make_layer_fab(tmp.parent / f"layer-fab-renamed-{len(failures)}")
    (fab5 / "board-F_Paste.gbr").rename(fab5 / "toppaste.gbr")
    renamed = layer.audit_layers(fab5, names_of(fab5), [], ["J1"], [], one_via)
    check("a readable paste layer with another file name is used",
          renamed["paste_layers"]["paste_front"]["file"] == "toppaste.gbr"
          and "no paste aperture under connector J1 pad 2" in "\n".join(renamed["problems"]))
    (fab5 / "toppaste.gbr").write_text("%TF.FileFunction,Paste,Top*%\nD03*\n")
    renamed_broken = layer.audit_layers(fab5, names_of(fab5), [], ["J1"], [], one_via)
    check("an unreadable paste layer with another file name is not a missing paste",
          renamed_broken["problems"] == []
          and any(n["file"] == "toppaste.gbr" and n["role"] == "paste_front" for n in renamed_broken["not_checked"])
          and any(n["check"] == "paste under connector J1 on the front side" for n in renamed_broken["not_checked"]))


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
        result["problems"] = [p for p in result["problems"] if "module" in p or "connector" in p or "drill tool" in p]
        enforced = tools.verify_package(fab, ["U1"], ["J1"], no_paste_refs=["U1"])
        enforced["problems"] = [p for p in enforced["problems"] if "module" in p or "connector" in p or "drill tool" in p]
        missing = tools.verify_package(fab, [], [], board=tmp / "missing.kicad_pcb")
    finally:
        tools.board_layer_data = real_probe
    check("package audit finds the board next to the fab directory",
          result["board"]["file"] == str(board))
    check("package audit runs the position checks when the board can be read",
          result["layers"]["via_tenting"]["checked"] is True)
    check("layer rules reach the package problems and warnings",
          any("connector J1 pad 2" in p for p in result["problems"])
          and any("paste aperture under module U1" in w for w in result["layers"]["warnings"]))
    check("a no-paste rule turns the paste warning into a problem",
          any("paste aperture under module U1 on pad 1" in p for p in enforced["problems"]))
    check("a board file that does not exist is reported and the audit still runs",
          missing["board"]["error"] == "the board file does not exist"
          and missing["layers"]["via_tenting"]["checked"] is False
          and not any(("module" in p or "connector" in p or "drill tool" in p) for p in missing["problems"]))
    check("complete is false only when something could not be checked",
          result["complete"] is False
          and any(n["check"] == "via tenting on the back side" for n in result["layers"]["not_checked"]))
    (fab / "board-B_Paste.gbr").write_text("%TF.FileFunction,Paste,Bot*%\nD03*\n")
    unreadable = tools.verify_package(fab, [], [])
    check("a layer that cannot be parsed lowers complete, not pass",
          unreadable["complete"] is False
          and any(n["file"] == "board-B_Paste.gbr" for n in unreadable["layers"]["not_checked"]))

    tools.board_layer_data = lambda pcb, refs=(): {"error": "no pcbnew here", "attempts": []}
    try:
        result = tools.verify_package(fab, [], [], board=board)
    finally:
        tools.board_layer_data = real_probe
    check("missing pcbnew is reported and does not invent findings",
          result["board"]["error"] == "no pcbnew here" and result["layers"]["via_tenting"]["checked"] is False
          and not any(("module" in p or "connector" in p or "drill tool" in p) for p in result["problems"]))


def test_kicad_python_discovery(tmp):
    root = tmp / f"kicad-install-{len(failures)}"
    for folder in ("bin", "pathbin"):
        (root / folder).mkdir(parents=True)
    for name in ("bin/kicad-cli", "bin/python3", "pathbin/python3", "other-python"):
        (root / name).write_text("#!/bin/sh\n")
        (root / name).chmod(0o755)
    saved = os.environ.get("PATH"), os.environ.get("KICAD_PYTHON"), os.environ.get("KICAD_PCBNEW_PATH")
    cwd = os.getcwd()
    try:
        os.environ["PATH"] = f"{root / 'pathbin'}:{root / 'bin'}"
        os.environ.pop("KICAD_PYTHON", None)
        os.environ.pop("KICAD_PCBNEW_PATH", None)
        cli = tools._kicad_cli()
        check("kicad-cli is found and resolved", cli == (root / "bin" / "kicad-cli").resolve())
        found = tools.kicad_python_candidates(cli)
        check("the Python next to kicad-cli is tried first",
              found[0] == ("bundled with kicad-cli", str(root / "bin" / "python3")))
        check("the system and PATH interpreters follow without repeats",
              [source for source, _path in found[1:]] == ["system", "on PATH"] and len(found) == 3)
        os.environ["KICAD_PYTHON"] = str(root / "other-python")
        check("KICAD_PYTHON leads the list",
              tools.kicad_python_candidates(cli)[0] == ("KICAD_PYTHON", str(root / "other-python")))
        os.environ["KICAD_PYTHON"] = str(root / "missing-python")
        check("a KICAD_PYTHON that is not a file is skipped", tools.kicad_python_candidates(cli) == found)
        os.environ.pop("KICAD_PYTHON", None)
        (root / "bin").chmod(0o777)
        loosened = tools.kicad_python_candidates(cli)
        check("a Python in a folder others can write is not trusted",
              loosened[0][0] == "system" and not any("bundled" in source for source, _path in loosened))
        (root / "bin").chmod(0o755)
        os.chdir(root / "bin")
        os.environ["PATH"] = "."
        check("a program found through a relative PATH entry is ignored", tools._kicad_cli() is None)
        os.chdir(cwd)
        os.environ["PATH"] = f"{root / 'pathbin'}:{root / 'bin'}"

        check("no explicit bindings directory without the setting", tools.explicit_bindings_dir() is None)
        dist = root / "lib" / "python3" / "dist-packages"
        check("no derived directory without pcbnew.py", tools.derived_bindings_dir(cli) is None)
        dist.mkdir(parents=True)
        (dist / "pcbnew.py").write_text("")
        check("bindings inside the KiCad install are found when trusted",
              tools.derived_bindings_dir(cli) == dist)
        dist.chmod(0o777)
        check("a bindings directory others can write is not used", tools.derived_bindings_dir(cli) is None)
        dist.chmod(0o755)
        (root / "elsewhere").mkdir()
        (root / "elsewhere" / "pcbnew.py").write_text("")
        os.environ["KICAD_PCBNEW_PATH"] = str(root / "elsewhere")
        check("KICAD_PCBNEW_PATH is used as given", tools.explicit_bindings_dir() == root / "elsewhere")
        os.environ["KICAD_PCBNEW_PATH"] = str(root / "nowhere")
        check("a KICAD_PCBNEW_PATH without pcbnew.py is ignored", tools.explicit_bindings_dir() is None)
        os.environ.pop("KICAD_PCBNEW_PATH", None)
        check("the derived directory is offered only to the bundled Python",
              tools._probe_paths("on PATH", None) == ("", "", False))
        check("the bundled Python gets the derived directory last",
              tools._probe_paths("bundled with kicad-cli", None) == ("", str(dist), False))
        check("a directory given for a run goes first and nothing else is added",
              tools._probe_paths("bundled with kicad-cli", str(root / "elsewhere"))
              == (str(root / "elsewhere"), "", True))
    finally:
        os.chdir(cwd)
        for name, value in zip(("PATH", "KICAD_PYTHON", "KICAD_PCBNEW_PATH"), saved):
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def test_geometry_uses_discovery(tmp):
    board = tmp / "demo.kicad_pcb"
    board.write_text("(kicad_pcb)\n")
    bindings = tmp / f"bindings-{len(failures)}"
    (bindings / "pcbnew.py").parent.mkdir()
    (bindings / "pcbnew.py").write_text("")
    derived = tmp / f"derived-{len(failures)}"
    calls = []

    def fake_run(cmd, cwd=None, timeout=300):
        calls.append(cmd)
        return 0, json.dumps({"footprints": 1, "tracks": 0, "vias": 0, "via_sizes": [], "zones": [],
                              "pcbnew_file": str(bindings / "pcbnew.py")}), ""

    real = (tools._run, tools.kicad_python_candidates, tools.explicit_bindings_dir, tools.derived_bindings_dir)
    tools._run = fake_run
    tools.kicad_python_candidates = lambda kicad_cli=None: [("test", sys.executable)]
    tools.explicit_bindings_dir = lambda: bindings
    tools.derived_bindings_dir = lambda kicad_cli=None: derived
    try:
        result = tools.board_geometry(board)
    finally:
        tools._run, tools.kicad_python_candidates, tools.explicit_bindings_dir, tools.derived_bindings_dir = real
    check("a directory the user chose is placed first on the import path",
          calls == [[sys.executable, "-I", "-c", tools.PCBNEW_PROBE, str(board), str(bindings), ""]])
    check("the result names the interpreter, the bindings directory and the bindings file",
          result["pcbnew_python"] == sys.executable and result["pcbnew_python_source"] == "test"
          and result["pcbnew_bindings_dir"] == str(bindings)
          and result["pcbnew_file"] == str(bindings / "pcbnew.py")
          and "bindings_dir_not_used" not in result and "earlier_attempts" not in result)

    def bundled_fails(cmd, cwd=None, timeout=300):
        calls.append(cmd)
        if cmd[0] == "/fake/bundled-python":
            return 1, "", "ModuleNotFoundError: No module named 'pcbnew'"
        return 0, json.dumps({"footprints": 1, "tracks": 0, "vias": 0, "via_sizes": [], "zones": []}), ""

    calls.clear()
    tools._run = bundled_fails
    tools.explicit_bindings_dir = lambda: None
    tools.derived_bindings_dir = lambda kicad_cli=None: derived
    tools.kicad_python_candidates = lambda kicad_cli=None: [
        ("bundled with kicad-cli", "/fake/bundled-python"), ("on PATH", "/fake/path-python")]
    try:
        result = tools.board_geometry(board)
    finally:
        tools._run, tools.kicad_python_candidates, tools.explicit_bindings_dir, tools.derived_bindings_dir = real
    check("the derived directory is appended only for the bundled interpreter",
          [c[-2:] for c in calls] == [["", str(derived)], ["", ""]])
    check("a failed first interpreter is reported when a later one works",
          result["pcbnew_python"] == "/fake/path-python" and result["pcbnew_python_source"] == "on PATH"
          and result["earlier_attempts"][0]["python"] == "/fake/bundled-python"
          and "pcbnew_bindings_dir_appended" not in result)

    def elsewhere(cmd, cwd=None, timeout=300):
        calls.append(cmd)
        return 0, json.dumps({"footprints": 1, "tracks": 0, "vias": 0, "via_sizes": [], "zones": [],
                              "pcbnew_file": "/usr/lib/python3/dist-packages/pcbnew.py"}), ""

    calls.clear()
    tools._run = elsewhere
    tools.explicit_bindings_dir = lambda: bindings
    tools.kicad_python_candidates = lambda kicad_cli=None: [("test", sys.executable)]
    try:
        result = tools.board_geometry(board)
    finally:
        tools._run, tools.kicad_python_candidates, tools.explicit_bindings_dir, tools.derived_bindings_dir = real
    check("a chosen directory that was not used is reported",
          "not from the directory that was given" in result["bindings_dir_not_used"]
          and calls[0][-2] == str(bindings))


def test_explicit_bindings_path(tmp):
    fake = tmp / f"fake-bindings-{len(failures)}"
    fake.mkdir()
    (fake / "pcbnew.py").write_text("import sys\nprint('EXPLICIT_PCBNEW_LOADED')\nsys.exit(7)\n")
    board = tmp / "demo.kicad_pcb"
    board.write_text("(kicad_pcb)\n")
    seen = []
    real_run = tools._run

    def recording_run(cmd, cwd=None, timeout=300):
        out = real_run(cmd, cwd=cwd, timeout=timeout)
        seen.append((cmd, out))
        return out

    tools._run = recording_run
    try:
        tools.board_geometry(board, pythons=[sys.executable], bindings=fake)
        explicit = [out for cmd, out in seen if cmd[-2] == str(fake)]
        seen.clear()
        tools.board_geometry(board, pythons=[sys.executable], bindings="")
        default = [out for cmd, out in seen if cmd[-2:] == ["", ""]]
    finally:
        tools._run = real_run
    check("an explicit bindings directory is placed first and is used by the probe",
          len(explicit) == 1 and "EXPLICIT_PCBNEW_LOADED" in explicit[0][1])
    check("without it the probe stays isolated",
          len(default) == 1 and "EXPLICIT_PCBNEW_LOADED" not in default[0][1] + default[0][2])


def test_version_warning():
    real = tools._run

    def mixed(cmd, cwd=None, timeout=300):
        if cmd[0] == "kicad-cli":
            return 0, "KiCad 9.0.9\n", ""
        if cmd[3] == tools.PCBNEW_LAYER_PROBE:
            return 0, json.dumps({"pcbnew_version": "8.0.8-x", "pads": [], "vias": []}), ""
        return 0, json.dumps({"pcbnew_version": "8.0.8-x", "vias": 0}), ""

    tools._run = mixed
    try:
        result = tools.board_geometry("demo.kicad_pcb", pythons=["/usr/bin/python3"], bindings="")
        layers = tools.board_layer_data("demo.kicad_pcb", ["U1"], pythons=["/usr/bin/python3"], bindings="")
    finally:
        tools._run = real
    check("a version gap between pcbnew and kicad-cli is reported for geometry",
          "8.0.8" in result["version_warning"] and "9.0.9" in result["version_warning"])
    check("the same warning is given for pad and via data",
          "8.0.8" in layers["version_warning"] and layers["pcbnew_python"] == "/usr/bin/python3")

    def same(cmd, cwd=None, timeout=300):
        if cmd[0] == "kicad-cli":
            return 0, "9.0.9\n", ""
        return 0, json.dumps({"pcbnew_version": "9.0.9-9.0.9~ubuntu", "vias": 0}), ""

    tools._run = same
    try:
        result = tools.board_geometry("demo.kicad_pcb", pythons=["/usr/bin/python3"], bindings="")
    finally:
        tools._run = real
    check("matching versions raise no warning", "version_warning" not in result)


def test_package_reports_bindings_origin(tmp):
    fab = tmp / f"layer-fab-origin-{len(failures)}"
    fab.mkdir()
    (fab / "README.md").write_text("demo")
    board = tmp / "demo-origin.kicad_pcb"
    board.write_text("(kicad_pcb)\n")
    real_probe = tools.board_layer_data
    provenance = {"pcbnew_python": "/usr/bin/python3", "pcbnew_python_source": "system",
                  "pcbnew_file": "/usr/lib/python3/dist-packages/pcbnew.py", "pcbnew_version": "9.0.9-x",
                  "version_warning": "the Python bindings are pcbnew 8.0.8 but kicad-cli is 9.0.9"}
    tools.board_layer_data = lambda pcb, refs=(): dict(FAKE_BOARD, **provenance)
    try:
        result = tools.verify_package(fab, [], [], board=board)
    finally:
        tools.board_layer_data = real_probe
    check("package mode reports which Python and bindings file were used",
          result["board"]["pcbnew_python"] == "/usr/bin/python3"
          and result["board"]["pcbnew_file"] == "/usr/lib/python3/dist-packages/pcbnew.py"
          and result["board"]["pcbnew_version"] == "9.0.9-x"
          and result["board"]["version_warning"] == provenance["version_warning"])
    failure = {"error": "board pad and via data unavailable",
               "attempts": [{"python": "/x", "exit_code": 1, "stderr": "No module named 'pcbnew'"}],
               "hint": "Each interpreter ran in isolated mode",
               "bindings_dir_note": "KICAD_PCBNEW_PATH is set to '/nowhere', which has no pcbnew.py"}
    tools.board_layer_data = lambda pcb, refs=(): dict(failure)
    try:
        result = tools.verify_package(fab, [], [], board=board)
    finally:
        tools.board_layer_data = real_probe
    check("a failed probe in package mode keeps the attempts, the hint and the note",
          result["board"]["error"] == failure["error"] and result["board"]["attempts"] == failure["attempts"]
          and result["board"]["hint"] == failure["hint"]
          and result["board"]["bindings_dir_note"] == failure["bindings_dir_note"])


def test_bindings_path_note(tmp):
    empty = tmp / f"empty-bindings-{len(failures)}"
    empty.mkdir()
    real_run, real_value = tools._run, os.environ.get("KICAD_PCBNEW_PATH")
    try:
        os.environ["KICAD_PCBNEW_PATH"] = str(empty)
        tools._run = lambda cmd, cwd=None, timeout=300: (0, json.dumps({"vias": 0}), "")
        unused = tools.board_geometry("demo.kicad_pcb", pythons=["/usr/bin/python3"])
        (empty / "pcbnew.py").write_text("")
        used = tools.board_geometry("demo.kicad_pcb", pythons=["/usr/bin/python3"])
    finally:
        tools._run = real_run
        if real_value is None:
            os.environ.pop("KICAD_PCBNEW_PATH", None)
        else:
            os.environ["KICAD_PCBNEW_PATH"] = real_value
    check("a KICAD_PCBNEW_PATH without pcbnew.py is reported as unused",
          "was not used" in unused["bindings_dir_note"] and "pcbnew_bindings_dir" not in unused)
    check("no note when the directory holds pcbnew.py",
          "bindings_dir_note" not in used and used["pcbnew_bindings_dir"] == str(empty))


def main():
    tmp = Path(_tmp)
    test_export_gate(tmp)
    test_package_audit(tmp)
    test_geometry_probe(tmp)
    test_probe_isolation(tmp)
    test_layer_parsers()
    test_layer_audit(tmp)
    test_package_with_layers(tmp)
    test_kicad_python_discovery(tmp)
    test_geometry_uses_discovery(tmp)
    test_explicit_bindings_path(tmp)
    test_version_warning()
    test_package_reports_bindings_origin(tmp)
    test_bindings_path_note(tmp)
    print()
    if failures:
        print(f"{len(failures)} test(s) failed: {failures}")
        return 1
    print("All smoke tests passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
