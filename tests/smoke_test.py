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
    (fab / "README.md").write_text("demo")
    (fab / "board-F_Cu.gbr").write_text("G04 demo*")
    (fab / "board-PTH.drl").write_text("M48\n")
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


def main():
    tmp = Path(_tmp)
    test_export_gate(tmp)
    test_package_audit(tmp)
    print()
    if failures:
        print(f"{len(failures)} test(s) failed: {failures}")
        return 1
    print("All smoke tests passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
